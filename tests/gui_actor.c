/* External test actor: real GTK callback/history/pixelpipe, never production.
 *
 * Default scenario: activation on a fresh import, one undo and redo, live WB,
 * the terminal error and recovery. With NIKON_GUI_SCENARIO=instances it instead
 * checks contract v2 activation of color calibration: rejected modes leave
 * history unchanged, pure-CAT instances are disabled, authored instances keep
 * their basis with the pipeline illuminant, undo and redo. With
 * NIKON_GUI_SCENARIO=liveness it checks contract v2 error liveness: failing
 * full and preview runs are held after colorin has raised the terminal error
 * while the GTK thread edits, zooms, invalidates or requests new nodes; one
 * invalidation is paused by a hardware watchpoint right after its status write
 * until the failing jobs have ended, and one request writes only the status.
 * NIKON_GUI_SCENARIO=failing_save leaves an edit that fails, and failing_open
 * opens it: both pipes must rest in ERROR with the load ended and the module
 * controls up, and an edit must recover them. NIKON_GUI_SCENARIO=compare shows
 * a failing history step against the live edit (darktable's history compare,
 * which selects a snapshot): one render per view, however often it is asked
 * for again, while the live edit keeps rendering; then a good step.
 * With NIKON_GUI_SCENARIO=version9, on a NEF of a version-9 model
 * (the Z 8 or another) and a module that admits it, it checks its white
 * balance contexts. A one-pixel probe through colorin's real process
 * callback, sharing the preview piece's prepared state, runs as shot, changed,
 * disabled and restored without a commit (changed and disabled give the same
 * manual state); with finite input RGB, NaN and both infinities in an enabled
 * coefficient must stop and zero the output, and a finite keyless gain must
 * give the manual output. Then the live full and preview pipes go as shot ->
 * changed -> restored -> disabled -> enabled, each rendering both pipes, with
 * no zero-filled input after colorin. Before returning to an earlier state the
 * actor flushes both idle pipes' caches, so that colorin runs again. For each
 * state it records each pipe's latest colorin call after the edit: its WB
 * descriptor and 16 input and output samples, which the driver compares with
 * the independent reference on that call's own input. With
 * NIKON_GUI_SCENARIO=refused, on a module that does not admit the camera,
 * activation is refused and leaves history and parameters unchanged. */
#define _GNU_SOURCE
#include "develop/develop.h"
#include "develop/imageop.h"
#include "develop/blend.h"
#include "develop/frame.h"
#include "develop/pixelpipe_hb.h"
#include "common/undo.h"
#include "common/chromatic_adaptation.h"
#include "common/illuminants.h"
#include "control/control.h"
#include "libs/lib.h"
#include "offline_photo.h"
#include <gmodule.h>
#include <glib/gstdio.h>
#include <dlfcn.h>
#include <linux/hw_breakpoint.h>
#include <linux/perf_event.h>
#include <signal.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <stdio.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

/* Programs that darktable starts must not load this library too: it needs
   symbols only darktable has. On newer systems GTK's icon loader is one. */
__attribute__((constructor)) static void keep_from_child_programs(void)
{
  unsetenv("LD_PRELOAD");
}

typedef void (*gui_init_fn)(dt_iop_module_t *);
typedef void (*commit_fn)(dt_iop_module_t *, dt_iop_params_t *, dt_dev_pixelpipe_t *, dt_dev_pixelpipe_iop_t *);
typedef void (*process_fn)(dt_iop_module_t *, dt_dev_pixelpipe_iop_t *, const void *, void *,
                           const dt_iop_roi_t *, const dt_iop_roi_t *);
static gui_init_fn original_gui;
static commit_fn original_commit;
static process_fn original_process;
static int preview_commits, preview_calls, preview_wb_red_bits, observed_recommit;
static int direct_request, direct_result, direct_commits_before, direct_commits_after;
static float direct_first[4], direct_second[4], direct_replay[4];
static float expected_red;
static int stage, ticks, stable_ticks, saved_commit, saved_calls, error_calls;
static int stable_commits = -1, stable_calls = -1;
static guint actor_timer;
static float valid_green;

typedef struct snapshot_t
{
  dt_iop_module_t *module;
  void *bytes;
  int size;
  gboolean enabled;
  gboolean has_blend;
  dt_develop_blend_params_t blend;
  int multi_priority;
} snapshot_t;
#define SNAPSHOT_MAX 24
static snapshot_t before[SNAPSHOT_MAX], after[SNAPSHOT_MAX], refused[SNAPSHOT_MAX];
static dt_iop_module_t *find_module(dt_develop_t *dev, const char *name);
static int before_count, after_count;

/* Downstream identity: the first module the preview pipe runs after a Nikon
 * colorin call receives colorin's output bytes unchanged. */
typedef struct plugin_process_t { GModule *module; process_fn process; } plugin_process_t;
static plugin_process_t plugins[256];
static int plugin_count;
static GMutex plugin_lock, downstream_lock;
static int downstream_arm, downstream_await, downstream_equal, downstream_differ;
static int colorin_order;
static gchar colorin_hash[65], downstream_hash[65], downstream_op[64];
static int downstream_width, downstream_height;

/* Contract v2 instance scenario. */
typedef struct cat_case_t
{
  const char *label;
  dt_illuminant_t illuminant; // stored before activation
  dt_adaptation_t basis;      // stored before activation
  gboolean identity;          // clip off and gamut 0
  gboolean masked;            // blending with a parametric mask
  gboolean disabled;          // instance switched off before activation
  gboolean pure_cat;          // expected to be disabled by activation
  dt_adaptation_t expected;   // basis after activation
  dt_iop_module_t *module;
  double gain_minus_one[3], p_minus_one, max_probe_relative;
  gboolean gains_checked, probes_checked;
} cat_case_t;
static cat_case_t cases[] =
{
  { "linear_bradford", DT_ILLUMINANT_D, DT_ADAPTATION_LINEAR_BRADFORD, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_LINEAR_BRADFORD },
  { "full_bradford", DT_ILLUMINANT_A, DT_ADAPTATION_FULL_BRADFORD, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_FULL_BRADFORD },
  { "cat16", DT_ILLUMINANT_CUSTOM, DT_ADAPTATION_CAT16, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_CAT16 },
  { "xyz", DT_ILLUMINANT_E, DT_ADAPTATION_XYZ, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_XYZ },
  { "rgb", DT_ILLUMINANT_D, DT_ADAPTATION_RGB, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_RGB },
  { "white_balance_illuminant", DT_ILLUMINANT_FROM_WB, DT_ADAPTATION_LINEAR_BRADFORD, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_CAT16 },
  { "camera_illuminant", DT_ILLUMINANT_CAMERA, DT_ADAPTATION_LINEAR_BRADFORD, TRUE, FALSE, FALSE, FALSE, DT_ADAPTATION_CAT16 },
  { "masked_defaults", DT_ILLUMINANT_D, DT_ADAPTATION_CAT16, FALSE, TRUE, FALSE, FALSE, DT_ADAPTATION_CAT16 },
  { "pure_cat_copy", DT_ILLUMINANT_BB, DT_ADAPTATION_CAT16, FALSE, FALSE, FALSE, TRUE, DT_ADAPTATION_CAT16 },
  { "disabled_detection", DT_ILLUMINANT_DETECT_EDGES, DT_ADAPTATION_CAT16, FALSE, FALSE, TRUE, FALSE, DT_ADAPTATION_CAT16 },
};
#define CASE_COUNT ((int)G_N_ELEMENTS(cases))
#define CASE_REFUSAL 2
static dt_iop_module_t *stock_cat;
static const char *refusal_label = "", *failed_case = "";

/* Error liveness scenario. A darkroom pipe's failing colorin call can be held,
 * after it has raised the terminal error and before the host sees it, while
 * the GTK thread makes a change. */
enum { PORT_FULL, PORT_PREVIEW, PORT_COUNT };
enum { HOLD_IDLE, HOLD_ARMED, HOLD_HELD, HOLD_RELEASED };
static GMutex hold_lock;
static GCond hold_cond;
static int hold_state[PORT_COUNT], hold_timeouts;
static int port_calls[PORT_COUNT], port_commits[PORT_COUNT];
static int release_calls[PORT_COUNT], release_commits[PORT_COUNT];
static int zero_watch, zero_inputs[PORT_COUNT], downstream_inputs[PORT_COUNT];
static int zoom_flagged, zoom_calls[PORT_COUNT];

/* Failing open and history compare scenarios. */
enum { OPEN_SETTLE_TICKS = 16, COMPARE_TICKS = 20 };
static int open_calls[PORT_COUNT], open_loading[PORT_COUNT], open_controls;
static int image_requests, image_calls, image_failures; // dt_dev_image() and its colorin runs
typedef struct compare_step_t { const char *label; int requests, calls, failures, live_reruns[PORT_COUNT]; } compare_step_t;
enum { COMPARE_FAILING, COMPARE_ZOOM, COMPARE_LIVE_EDIT, COMPARE_GOOD, COMPARE_STEPS };
static compare_step_t compare_steps[COMPARE_STEPS] =
{ { "failing_step" }, { "failing_step_zoomed" }, { "live_edit" }, { "good_step" } };
static int compare_before[3], failing_end, good_end;

typedef struct live_case_t
{
  const char *label, *meaning;
  int reruns[PORT_COUNT];    // colorin calls after the held run was released
  int recommits[PORT_COUNT]; // colorin commits after the release
  int status[PORT_COUNT];    // pipe status when the case was judged
  int stop_word[PORT_COUNT]; // stop word right after a NODES request
  gboolean passed;
} live_case_t;
enum { LIVE_EDIT, LIVE_ZOOM, LIVE_INVALIDATE, LIVE_NODES, LIVE_SPLIT, LIVE_MARK, LIVE_RECOVERY, LIVE_COUNT };
static live_case_t live[LIVE_COUNT] =
{
  { "edit", "a white balance edit during failing runs reruns both, which render" },
  { "zoom", "zoom during and after failing runs does not rerun them" },
  { "invalidate", "an invalidation during failing runs reruns colorin once, not from cache" },
  { "nodes", "a NODES stop keeps ERROR; the rebuild request recommits and reruns" },
  { "split", "an invalidation paused after its status write until the failing jobs end still reruns both" },
  { "mark", "a status-only request during failing runs, as a color picker makes, reruns the preview" },
  { "recovery", "a valid white balance renders both pipes" },
};

/* The split case: the GTK thread's own dt_dev_invalidate_all() traps right
 * after it stores the preview pipe's status (a perf hardware write watchpoint
 * on that thread only). The trap releases the held runs and waits until each
 * job has left its pipe or restarted, then lets the invalidation finish. */
#ifndef TRAP_PERF
#define TRAP_PERF 6
#endif
// the build's -std=c99 -D_XOPEN_SOURCE=700 hides the glibc declaration
extern long syscall(long number, ...);
static volatile sig_atomic_t split_paused;
static dt_develop_t *split_dev;
static uint32_t split_timestamp_before;
static int split_timestamp_moved, split_pause_timeouts;
static int split_status_at_resume[PORT_COUNT];

/* Version-9 scenario. */
#include "version9_gui_samples.h"

typedef struct version9_step_t
{
  const char *label, *meaning;
  int status[PORT_COUNT], reruns[PORT_COUNT], recommits[PORT_COUNT];
  gboolean passed;
  version9_live_t live[PORT_COUNT];
} version9_step_t;
enum { VERSION9_AS_SHOT, VERSION9_CHANGED, VERSION9_RESTORED, VERSION9_DISABLED, VERSION9_ENABLED, VERSION9_STEPS };
static version9_step_t version9_steps[VERSION9_STEPS] =
{
  { "as_shot", "activation at the as-shot gains renders both pipes" },
  { "changed", "red gain x1.1 renders both pipes" },
  { "restored", "the as-shot gains restored render both pipes" },
  { "disabled", "white balance disabled renders both pipes" },
  { "enabled", "white balance enabled again renders both pipes" },
};
enum { VERSION9_PROBE_AS_SHOT, VERSION9_PROBE_CHANGED, VERSION9_PROBE_DISABLED, VERSION9_PROBE_RESTORED,
       VERSION9_PROBES };
static const char *const version9_probe_labels[VERSION9_PROBES]
  = { "as_shot", "red_x1.1", "wb_disabled", "as_shot_restored" };
static version9_live_t version9_latest[PORT_COUNT];
static int version9_nikon[PORT_COUNT], version9_probe_request, version9_probe_result, version9_probe_commits[2];
static float version9_probe_out[VERSION9_PROBES][4];
static int version9_probe_shutdown[VERSION9_PROBES];
static float version9_red;
static int version9_preset;
static const char *version9_failed = "";

static gboolean scenario(const char *name)
{
  const char *value = getenv("NIKON_GUI_SCENARIO");
  return value && !strcmp(value, name);
}

/* The amendment's float32 replication of the PIPE residual (gain - 1). */
static gboolean table_gains(const dt_adaptation_t basis, double gain[3], double *p)
{
  static const double bradford[3] = { -2.04e-4, 2.09e-4, -5.70e-4 };
  static const double cat16[3] = { -1.00e-4, 5.6e-5, -5.05e-4 };
  const double *row = NULL;
  *p = NAN;
  switch(basis)
  {
    case DT_ADAPTATION_FULL_BRADFORD: *p = -4.76e-5; // fallthrough
    case DT_ADAPTATION_LINEAR_BRADFORD: row = bradford; break;
    case DT_ADAPTATION_CAT16: row = cat16; break;
    case DT_ADAPTATION_XYZ: gain[0] = gain[1] = gain[2] = 0.0; return TRUE;
    default: return FALSE;
  }
  memcpy(gain, row, 3 * sizeof(double));
  return TRUE;
}

/* Verbatim layout of dt_iop_channelmixer_rbg_data_t at the pinned upstream;
 * the fields it is checked by are compared with the committed parameters. */
typedef struct cat_piece_data_t
{
  dt_colormatrix_t MIX;
  float DT_ALIGNED_PIXEL saturation[4];
  float DT_ALIGNED_PIXEL lightness[4];
  float DT_ALIGNED_PIXEL grey[4];
  dt_aligned_pixel_t illuminant;
  float p, gamut;
  gboolean apply_grey;
  gboolean clip;
  dt_adaptation_t adaptation;
  dt_illuminant_t illuminant_type;
  int version;
} cat_piece_data_t;

static void actor_result(const char *status, const char *message)
{
  const char *path = getenv("NIKON_GUI_RESULT");
  FILE *f = path ? g_fopen(path, "w") : NULL;
  if(f)
  {
    dt_develop_t *dev = darktable.develop;
    dt_iop_module_t *ci = dev ? find_module(dev, "colorin") : NULL;
    dt_iop_module_t *wb = dev ? find_module(dev, "temperature") : NULL;
    gchar *ci_hash = ci && ci->params ? g_compute_checksum_for_data(G_CHECKSUM_SHA256, ci->params, ci->params_size) : NULL;
    gchar *wb_hash = wb && wb->params ? g_compute_checksum_for_data(G_CHECKSUM_SHA256, wb->params, wb->params_size) : NULL;
    fprintf(f, "{\"colorin_params_sha256\":\"%s\",\"wb_params_sha256\":\"%s\",\"wb_enabled\":%s,\"status\":\"%s\",\"message\":\"%s\",\"stage\":%d,"
               "\"preview_commits\":%d,\"preview_calls\":%d,\"wb_recommitted_colorin\":%s,\"no_recommit_probe\":%d}\n", ci_hash ? ci_hash : "", wb_hash ? wb_hash : "", wb && wb->enabled ? "true" : "false",
            status, message, stage,
            __atomic_load_n(&preview_commits, __ATOMIC_RELAXED),
            __atomic_load_n(&preview_calls, __ATOMIC_RELAXED), observed_recommit ? "true" : "false",
            __atomic_load_n(&direct_result, __ATOMIC_RELAXED));
    fclose(f);
    g_free(ci_hash); g_free(wb_hash);
    char extra[4096];
    if(__atomic_load_n(&direct_result, __ATOMIC_ACQUIRE))
    {
      snprintf(extra, sizeof(extra), "%s.probe.json", path);
      f = g_fopen(extra, "w");
      if(f)
      {
        fprintf(f, "{\"meaning\":\"synthetic same-pixel context change, not a scene WB experiment\","
                "\"input_rgba\":[0.800000011920929,0.15000000596046448,0.4000000059604645,1],"
                "\"wb_q9\":[[927,512,642],[878,512,890]],"
                "\"first\":[%.9g,%.9g,%.9g,%.9g],\"second\":[%.9g,%.9g,%.9g,%.9g],"
                "\"replay\":[%.9g,%.9g,%.9g,%.9g],\"commits_before\":%d,\"commits_after\":%d}\n",
                direct_first[0],direct_first[1],direct_first[2],direct_first[3],
                direct_second[0],direct_second[1],direct_second[2],direct_second[3],
                direct_replay[0],direct_replay[1],direct_replay[2],direct_replay[3],
                direct_commits_before,direct_commits_after);
        fclose(f);
      }
    }
    g_mutex_lock(&downstream_lock);
    if(downstream_equal || downstream_differ)
    {
      snprintf(extra, sizeof(extra), "%s.downstream.json", path);
      f = g_fopen(extra, "w");
      if(f)
      {
        fprintf(f, "{\"meaning\":\"preview input of the first module run after a Nikon colorin call\","
                "\"module\":\"%s\",\"width\":%d,\"height\":%d,\"colorin_output_sha256\":\"%s\","
                "\"downstream_input_sha256\":\"%s\",\"equal_runs\":%d,\"differing_runs\":%d}\n",
                downstream_op, downstream_width, downstream_height, colorin_hash, downstream_hash,
                downstream_equal, downstream_differ);
        fclose(f);
      }
    }
    g_mutex_unlock(&downstream_lock);
    if(scenario("liveness"))
    {
      snprintf(extra, sizeof(extra), "%s.liveness.json", path);
      f = g_fopen(extra, "w");
      if(f)
      {
        fprintf(f, "{\"ports\":[\"full\",\"preview\"],\"status_codes\":{\"DIRTY\":%d,\"RUNNING\":%d,\"VALID\":%d,"
                "\"INVALID\":%d,\"ERROR\":%d},\"stop_error\":%d,\"cases\":[",
                DT_DEV_PIXELPIPE_DIRTY, DT_DEV_PIXELPIPE_RUNNING, DT_DEV_PIXELPIPE_VALID,
                DT_DEV_PIXELPIPE_INVALID, DT_DEV_PIXELPIPE_ERROR, DT_DEV_PIXELPIPE_STOP_ERROR);
        for(int i = 0; i < LIVE_COUNT; i++)
        {
          const live_case_t *c = &live[i];
          fprintf(f, "%s{\"label\":\"%s\",\"meaning\":\"%s\",\"passed\":%s,\"reruns\":[%d,%d],"
                  "\"recommits\":[%d,%d],\"status\":[%d,%d]", i ? "," : "", c->label, c->meaning,
                  c->passed ? "true" : "false", c->reruns[0], c->reruns[1], c->recommits[0], c->recommits[1],
                  c->status[0], c->status[1]);
          if(i == LIVE_NODES) fprintf(f, ",\"stop_word\":[%d,%d]", c->stop_word[0], c->stop_word[1]);
          if(i == LIVE_ZOOM) fprintf(f, ",\"zoom_flag_set\":%s", zoom_flagged ? "true" : "false");
          if(i == LIVE_SPLIT)
            fprintf(f, ",\"paused\":%s,\"timestamp_moved_at_pause\":%s,\"pause_timeouts\":%d,"
                    "\"status_at_resume\":[%d,%d]", split_paused ? "true" : "false",
                    split_timestamp_moved ? "true" : "false", split_pause_timeouts,
                    split_status_at_resume[0], split_status_at_resume[1]);
          fputs("}", f);
        }
        fprintf(f, "],\"downstream_inputs\":[%d,%d],\"zero_filled_inputs\":[%d,%d],\"hold_timeouts\":%d}\n",
                __atomic_load_n(&downstream_inputs[0], __ATOMIC_RELAXED),
                __atomic_load_n(&downstream_inputs[1], __ATOMIC_RELAXED),
                __atomic_load_n(&zero_inputs[0], __ATOMIC_RELAXED),
                __atomic_load_n(&zero_inputs[1], __ATOMIC_RELAXED), hold_timeouts);
        fclose(f);
      }
    }
    if(scenario("version9"))
    {
      snprintf(extra, sizeof(extra), "%s.version9.json", path);
      f = g_fopen(extra, "w");
      if(f)
      {
        fprintf(f, "{\"ports\":[\"full\",\"preview\"],\"status_codes\":{\"VALID\":%d,\"ERROR\":%d},"
                "\"stop_error\":%d,\"failed_step\":\"%s\",\"steps\":[",
                DT_DEV_PIXELPIPE_VALID, DT_DEV_PIXELPIPE_ERROR, DT_DEV_PIXELPIPE_STOP_ERROR, version9_failed);
        for(int i = 0; i < VERSION9_STEPS; i++)
        {
          const version9_step_t *s = &version9_steps[i];
          fprintf(f, "%s{\"label\":\"%s\",\"meaning\":\"%s\",\"passed\":%s,\"status\":[%d,%d],\"reruns\":[%d,%d],"
                  "\"recommits\":[%d,%d],\"live\":[",
                  i ? "," : "", s->label, s->meaning, s->passed ? "true" : "false", s->status[0], s->status[1],
                  s->reruns[0], s->reruns[1], s->recommits[0], s->recommits[1]);
          version9_write_live(f, &s->live[PORT_FULL]);
          fputc(',', f);
          version9_write_live(f, &s->live[PORT_PREVIEW]);
          fputs("]}", f);
        }
        fputs("],", f);
        fprintf(f, "\"probe\":{\"meaning\":\"one pixel through the real preview piece and its prepared state on a shadow "
                "pipe, no commit\",\"result\":%d,\"commits_before\":%d,\"commits_after\":%d,\"input_rgba\":"
                "[0.300000012,0.200000003,0.100000001,0.625],\"cases\":[",
                version9_probe_result, version9_probe_commits[0], version9_probe_commits[1]);
        for(int k = 0; k < VERSION9_PROBES; k++)
          fprintf(f, "%s{\"label\":\"%s\",\"shutdown\":%d,\"output\":[%.9g,%.9g,%.9g,%.9g]}", k ? "," : "",
                  version9_probe_labels[k], version9_probe_shutdown[k], version9_probe_out[k][0],
                  version9_probe_out[k][1], version9_probe_out[k][2], version9_probe_out[k][3]);
        fprintf(f, "]},\"downstream_inputs\":[%d,%d],\"zero_filled_inputs\":[%d,%d]}\n",
                __atomic_load_n(&downstream_inputs[0], __ATOMIC_RELAXED),
                __atomic_load_n(&downstream_inputs[1], __ATOMIC_RELAXED),
                __atomic_load_n(&zero_inputs[0], __ATOMIC_RELAXED),
                __atomic_load_n(&zero_inputs[1], __ATOMIC_RELAXED));
        fclose(f);
      }
    }
    if(scenario("failing_open") || scenario("compare"))
    {
      snprintf(extra, sizeof(extra), "%s.%s.json", path, scenario("compare") ? "compare" : "failing_open");
      f = g_fopen(extra, "w");
      if(f)
      {
        if(scenario("compare"))
        {
          fprintf(f, "{\"requests\":\"dt_dev_image() calls for the shown step\",\"failing_end\":%d,"
                  "\"good_end\":%d,\"steps\":[", failing_end, good_end);
          for(int i = 0; i < COMPARE_STEPS; i++)
          {
            const compare_step_t *s = &compare_steps[i];
            fprintf(f, "%s{\"label\":\"%s\",\"requests\":%d,\"colorin_calls\":%d,\"terminal_errors\":%d,"
                    "\"live_reruns\":[%d,%d]}", i ? "," : "", s->label, s->requests, s->calls, s->failures,
                    s->live_reruns[0], s->live_reruns[1]);
          }
          fputs("]}\n", f);
        }
        else
          fprintf(f, "{\"ports\":[\"full\",\"preview\"],\"loading_at_rest\":[%d,%d],"
                  "\"colorin_calls_at_rest\":[%d,%d],\"controls_show_edit\":%s}\n", open_loading[0],
                  open_loading[1], open_calls[0], open_calls[1], open_controls ? "true" : "false");
        fclose(f);
      }
    }
    if(scenario("instances"))
    {
      snprintf(extra, sizeof(extra), "%s.instances.json", path);
      f = g_fopen(extra, "w");
      if(f)
      {
        fprintf(f, "{\"refused_modes\":\"%s\",\"failed_case\":\"%s\",\"cases\":[", refusal_label, failed_case);
        for(int i = 0; i < CASE_COUNT; i++)
        {
          const cat_case_t *c = &cases[i];
          double table[3], p;
          const gboolean has_table = table_gains(c->expected, table, &p);
          fprintf(f, "%s{\"label\":\"%s\",\"stored_illuminant\":%d,\"stored_basis\":%d,\"expected_basis\":%d,"
                  "\"identity\":%s,\"masked\":%s,\"disabled_before\":%s,\"expected_disabled\":%s,"
                  "\"enabled_after\":%s,\"gains_checked\":%s,\"probes_checked\":%s",
                  i ? "," : "", c->label, c->illuminant, c->basis, c->expected,
                  c->identity ? "true" : "false", c->masked ? "true" : "false",
                  c->disabled ? "true" : "false", c->pure_cat || c->disabled ? "true" : "false",
                  c->module && c->module->enabled ? "true" : "false",
                  c->gains_checked ? "true" : "false", c->probes_checked ? "true" : "false");
          if(c->gains_checked)
          {
            fprintf(f, ",\"gain_minus_one\":[%.9g,%.9g,%.9g]", c->gain_minus_one[0],
                    c->gain_minus_one[1], c->gain_minus_one[2]);
            if(has_table)
              fprintf(f, ",\"table_gain_minus_one\":[%.9g,%.9g,%.9g]", table[0], table[1], table[2]);
            if(c->expected == DT_ADAPTATION_FULL_BRADFORD)
              fprintf(f, ",\"p_minus_one\":%.9g,\"table_p_minus_one\":%.9g", c->p_minus_one, p);
          }
          if(c->probes_checked) fprintf(f, ",\"max_probe_relative\":%.9g", c->max_probe_relative);
          fputs("}", f);
        }
        fprintf(f, "],\"stock_instance_enabled_after\":%s,\"gain_tolerance\":1e-6,"
                "\"probe_tolerance\":\"max |out-in| <= 1e-3 * max |in| per probe\"}\n",
                stock_cat && stock_cat->enabled ? "true" : "false");
        fclose(f);
      }
    }
  }
  dt_control_quit();
}
static dt_iop_module_t *find_module(dt_develop_t *dev, const char *name)
{
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(!strcmp(m->op, name)) return m;
  }
  return NULL;
}
static int take_snapshot(dt_develop_t *dev, snapshot_t *snap)
{
  int n = 0;
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(strcmp(m->op, "colorin") && strcmp(m->op, "temperature") && strcmp(m->op, "channelmixerrgb")) continue;
    if(n >= SNAPSHOT_MAX || !m->params || m->params_size <= 0) return -1;
    free(snap[n].bytes);
    snap[n].module = m; snap[n].size = m->params_size; snap[n].enabled = m->enabled;
    snap[n].multi_priority = m->multi_priority;
    snap[n].has_blend = m->blend_params != NULL;
    if(m->blend_params) memcpy(&snap[n].blend, m->blend_params, sizeof(snap[n].blend));
    snap[n].bytes = malloc(m->params_size);
    if(!snap[n].bytes) return -1;
    memcpy(snap[n].bytes, m->params, m->params_size);
    n++;
  }
  return n;
}
/* The first difference goes to the log: module, instance and what differs, by
   field name or byte offset for its parameters. */
static gboolean equals_snapshot(snapshot_t *snap, int n)
{
  for(int i = 0; i < n; i++)
  {
    const dt_iop_module_t *m = snap[i].module;
    const uint8_t *was = snap[i].bytes, *is = m->params;
    int at = 0;
    while(m->params_size == snap[i].size && at < snap[i].size && was[at] == is[at]) at++;
    const char *what = m->enabled != snap[i].enabled ? "enabled"
      : m->multi_priority != snap[i].multi_priority ? "priority"
      : (m->blend_params != NULL) != snap[i].has_blend
        || (snap[i].has_blend && memcmp(m->blend_params, &snap[i].blend, sizeof(snap[i].blend))) ? "blending"
      : at < snap[i].size ? "parameters" : NULL;
    if(!what) continue;
    const char *field = "";
    for(dt_introspection_field_t *f = m->so->get_introspection_linear(); f && f->header.type != DT_INTROSPECTION_TYPE_NONE; f++)
      if(f->header.offset <= (size_t)at && (size_t)at < f->header.offset + f->header.size && f->header.type != DT_INTROSPECTION_TYPE_STRUCT)
      { field = f->header.field_name; break; }
    fprintf(stderr, "[nikon-gui-actor] %s instance %d differs: %s, byte %d %s\n", m->op, m->multi_priority, what, at, field);
    return FALSE;
  }
  return TRUE;
}
static const snapshot_t *snapshot_of(const snapshot_t *snap, int n, const dt_iop_module_t *m)
{
  for(int i = 0; i < n; i++) if(snap[i].module == m) return &snap[i];
  return NULL;
}
typedef struct history_state_t { guint items, undo; int end; } history_state_t;
static history_state_t history_state(dt_develop_t *dev)
{
  history_state_t s;
  dt_pthread_mutex_lock(&dev->history_mutex);
  s.items = g_list_length(dev->history);
  s.end = dev->history_end;
  dt_pthread_mutex_unlock(&dev->history_mutex);
  dt_pthread_mutex_lock(&darktable.undo->mutex);
  s.undo = g_list_length(darktable.undo->undo_list);
  dt_pthread_mutex_unlock(&darktable.undo->mutex);
  return s;
}
static GtkWidget *find_toggle(GtkWidget *widget)
{
  if(GTK_IS_CHECK_BUTTON(widget))
  {
    const char *label = gtk_button_get_label(GTK_BUTTON(widget));
    if(label && !strcmp(label, "Nikon scene-linear color")) return widget;
  }
  if(GTK_IS_CONTAINER(widget))
  {
    GList *children = gtk_container_get_children(GTK_CONTAINER(widget));
    GtkWidget *result = NULL;
    for(GList *l = children; l && !result; l = g_list_next(l)) result = find_toggle(l->data);
    g_list_free(children);
    return result;
  }
  return NULL;
}
static gboolean activation_settings(dt_iop_module_t *colorin, dt_iop_module_t *wb, const float *red,
                                    const float *green, const int *preset)
{
  int *type = colorin->so->get_p(colorin->params, "type");
  int *work = colorin->so->get_p(colorin->params, "type_work");
  const gboolean *late = wb->so->get_p(wb->params, "late_correction");
  /* preset 0 is "as shot": the pipe applies the image's own multipliers */
  return type && work && late && *type == DT_COLORSPACE_STANDARD_MATRIX && *work == DT_COLORSPACE_LIN_REC2020
         && !*late && wb->enabled && *preset == 0 && *red > 0 && *green > 0;
}
static int *cat_field(dt_iop_module_t *m, void *params, const char *name)
{
  return m->so->get_p(params, name);
}
/* The stock instance is classified independently: blending off and every
 * parameter byte equal to its defaults (the auto-applied preset stores none). */
static gboolean stock_defaults(dt_iop_module_t *m)
{
  return m->default_params && !memcmp(m->params, m->default_params, m->params_size)
         && (!m->blend_params || m->blend_params->mask_mode == DEVELOP_MASK_DISABLED);
}
static dt_iop_module_t *only_enabled_cat(dt_develop_t *dev, int *count)
{
  dt_iop_module_t *found = NULL;
  *count = 0;
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(!strcmp(m->op, "channelmixerrgb") && m->enabled) { found = m; (*count)++; }
  }
  return found;
}
static gboolean stable(void)
{
  const int commits = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
  const int calls = __atomic_load_n(&preview_calls, __ATOMIC_RELAXED);
  if(commits != stable_commits || calls != stable_calls)
  {
    stable_commits = commits; stable_calls = calls; stable_ticks = 0;
  }
  return ++stable_ticks >= 8;
}

/* Gains from the committed preview piece and probes through the module's real
 * process callback. Returns NULL on success, a reason otherwise. */
static const char *check_cat_piece(dt_develop_t *dev, cat_case_t *c)
{
  dt_dev_pixelpipe_iop_t *piece = NULL;
  for(GList *l = dev->preview_pipe->nodes; l; l = g_list_next(l))
  {
    dt_dev_pixelpipe_iop_t *candidate = l->data;
    if(candidate && candidate->module == c->module) piece = candidate;
  }
  if(!piece || !piece->enabled || !piece->data) return "no enabled preview piece";
  const cat_piece_data_t *data = piece->data;
  const int *clip = cat_field(c->module, c->module->params, "clip");
  const int *version = cat_field(c->module, c->module->params, "version");
  const float *gamut = (const float *)cat_field(c->module, c->module->params, "gamut");
  if(data->illuminant_type != DT_ILLUMINANT_PIPE || data->adaptation != c->expected
     || !clip || data->clip != *clip || !version || data->version != *version
     || !gamut || (*gamut == 0.f) != (data->gamut == 0.f))
    return "committed piece does not match the parameters (layout or commit)";
  double table[3], table_p;
  if(table_gains(c->expected, table, &table_p))
  {
    static const float bradford[3] = { 0.996078f, 1.020646f, 0.818155f };
    static const float cat16[3] = { 0.994535f, 1.000997f, 0.833036f };
    static const float xyz[3] = { 0.9642119944211994f, 1.0f, 0.8251882845188288f };
    const float *target = c->expected == DT_ADAPTATION_CAT16 ? cat16
                     : c->expected == DT_ADAPTATION_XYZ ? xyz : bradford;
    for(int k = 0; k < 3; k++)
    {
      const float gain = target[k] / data->illuminant[k];
      c->gain_minus_one[k] = (double)gain - 1.0;
      if(fabs(c->gain_minus_one[k] - table[k]) > 1e-6) return "PIPE gain outside 1e-6 of the table";
    }
    c->p_minus_one = (double)data->p - 1.0;
    if(c->expected == DT_ADAPTATION_FULL_BRADFORD && fabs(c->p_minus_one - table_p) > 1e-6)
      return "non-linear Bradford power outside 1e-6 of the table";
    c->gains_checked = TRUE;
  }
  if(!c->identity) return NULL;
  if(!c->module->process_plain) return "no process callback";
  float in[100] __attribute__((aligned(64)));
  float out[100] __attribute__((aligned(64)));
  for(int k = 0; k < 25; k++)
  {
    const double h = (k - 1) * G_PI / 12.0;
    in[4*k+0] = k ? (float)(0.3 + 0.25 * cos(h)) : 0.18f;
    in[4*k+1] = k ? (float)(0.3 + 0.25 * cos(h - 2.0 * G_PI / 3.0)) : 0.18f;
    in[4*k+2] = k ? (float)(0.3 + 0.25 * cos(h + 2.0 * G_PI / 3.0)) : 0.18f;
    in[4*k+3] = 1.0f;
  }
  dt_iop_roi_t roi = { 0, 0, 5, 5, 1.0f };
  c->module->process_plain(c->module, piece, in, out, &roi, &roi);
  c->max_probe_relative = 0.0;
  for(int k = 0; k < 25; k++)
  {
    double diff = 0.0, scale = 0.0;
    for(int ch = 0; ch < 3; ch++)
    {
      diff = fmax(diff, fabs((double)out[4*k+ch] - in[4*k+ch]));
      scale = fmax(scale, fabs((double)in[4*k+ch]));
    }
    if(!isfinite(diff)) return "probe output not finite";
    c->max_probe_relative = fmax(c->max_probe_relative, diff / scale);
  }
  if(c->max_probe_relative > 1e-3) return "probe moved more than 1e-3 relative";
  c->probes_checked = TRUE;
  return NULL;
}

static void configure_case(dt_develop_t *dev, cat_case_t *c)
{
  dt_iop_module_t *m = c->module;
  *cat_field(m, m->params, "illuminant") = c->illuminant;
  *cat_field(m, m->params, "adaptation") = c->basis;
  if(c->illuminant == DT_ILLUMINANT_D) *(float *)cat_field(m, m->params, "temperature") = 4500.f;
  if(c->identity)
  {
    *cat_field(m, m->params, "clip") = FALSE;
    *(float *)cat_field(m, m->params, "gamut") = 0.f;
  }
  if(c->masked)
  {
    /* 5.8 keeps a mask as a tree of groups: let the host convert a classic
       parametric one, since its panel knows no other kind */
    dt_develop_blend_params_t *bp = m->blend_params;
    bp->mask_mode = DEVELOP_MASK_ENABLED | DEVELOP_MASK_CONDITIONAL;
    bp->blendif |= 1u << DEVELOP_BLENDIF_GRAY_in;
    const float ramp[4] = { 0.1f, 0.3f, 1.0f, 1.0f };
    memcpy(&bp->blendif_parameters[4 * DEVELOP_BLENDIF_GRAY_in], ramp, sizeof(ramp));
    if(!dt_develop_blend_migrate_classic_mask(m, bp, -1) || !(bp->mask_mode & DEVELOP_MASK_FLEXI)
       || !dt_is_valid_maskid(bp->mask_id))
      fprintf(stderr, "[nikon-gui-actor] the host did not convert the parametric mask\n");
  }
  if(c->disabled)
  {
    m->enabled = FALSE;
    dt_dev_add_history_item(dev, m, FALSE);
  }
  else
    dt_dev_add_history_item(dev, m, TRUE);
  dt_iop_gui_update(m);
}

/* Each refused case must leave every module, the history and the undo list
 * exactly as they were. */
static const char *refuse_case(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, const char *field, int value)
{
  dt_iop_module_t *m = cases[CASE_REFUSAL].module;
  int *target = cat_field(m, m->params, field);
  const int saved = *target;
  *target = value;
  dt_dev_add_history_item(dev, m, TRUE);
  const int count = take_snapshot(dev, refused);
  const history_state_t state = history_state(dev);
  if(count < 3) return "cannot snapshot before refusal";
  gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  const history_state_t now = history_state(dev);
  const gboolean unchanged = !gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(button)) && !*nikon
    && equals_snapshot(refused, count) && now.items == state.items && now.end == state.end
    && now.undo == state.undo;
  *target = saved;
  dt_dev_add_history_item(dev, m, TRUE);
  return unchanged ? NULL : "refused activation changed history or parameters";
}

static gboolean instances_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *colorin,
                               dt_iop_module_t *wb, float *red, float *green, int *preset, int status)
{
  if(stage == 0 && status == DT_DEV_PIXELPIPE_VALID && !*nikon)
  {
    int count;
    stock_cat = only_enabled_cat(dev, &count);
    if(count != 1 || !stock_defaults(stock_cat))
    { actor_result("FAIL", "expected one auto-applied color calibration instance at its defaults"); return FALSE; }
    /* activation must also clear white balance's late correction */
    *(gboolean *)wb->so->get_p(wb->params, "late_correction") = TRUE;
    dt_dev_add_history_item(dev, wb, TRUE);
    for(int i = 0; i < CASE_COUNT; i++)
    {
      cases[i].module = dt_iop_gui_duplicate(stock_cat, TRUE);
      if(!cases[i].module || !cases[i].module->blend_params)
      { actor_result("FAIL", "cannot create a color calibration instance"); return FALSE; }
      configure_case(dev, &cases[i]);
    }
    fprintf(stderr, "[nikon-gui-actor] instances created\n");
    stage = 10; ticks = 0; stable_ticks = 0;
  }
  else if(stage == 10 && status == DT_DEV_PIXELPIPE_VALID && stable())
  {
    static const struct { const char *label, *field; int value; } refusals[] =
    {
      { "detect_surfaces", "illuminant", DT_ILLUMINANT_DETECT_SURFACES },
      { "detect_edges", "illuminant", DT_ILLUMINANT_DETECT_EDGES },
      { "unknown_illuminant", "illuminant", 42 },
      { "unknown_adaptation", "adaptation", DT_ADAPTATION_LAST + 3 },
    };
    for(size_t i = 0; i < G_N_ELEMENTS(refusals); i++)
    {
      const char *reason = refuse_case(dev, button, nikon, refusals[i].field, refusals[i].value);
      if(reason) { refusal_label = refusals[i].label; actor_result("FAIL", reason); return FALSE; }
    }
    refusal_label = "detect_surfaces,detect_edges,unknown_illuminant,unknown_adaptation";
    fprintf(stderr, "[nikon-gui-actor] refusals passed\n");
    stage = 11; ticks = 0; stable_ticks = 0;
  }
  else if(stage == 11 && status == DT_DEV_PIXELPIPE_VALID && stable())
  {
    before_count = take_snapshot(dev, before);
    if(before_count < 3) { actor_result("FAIL", "cannot snapshot instances"); return FALSE; }
    stage = 12; ticks = 0;
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  }
  else if(stage == 12 && status == DT_DEV_PIXELPIPE_VALID && *nikon)
  {
    if(!activation_settings(colorin, wb, red, green, preset))
    { actor_result("FAIL", "activation settings incorrect"); return FALSE; }
    const snapshot_t *s = snapshot_of(before, before_count, stock_cat);
    if(!s || stock_cat->enabled || memcmp(stock_cat->params, s->bytes, s->size))
    { actor_result("FAIL", "stock pure-CAT instance not disabled unchanged"); return FALSE; }
    for(int i = 0; i < CASE_COUNT; i++)
    {
      cat_case_t *c = &cases[i];
      dt_iop_module_t *m = c->module;
      s = snapshot_of(before, before_count, m);
      if(!s) { actor_result("FAIL", "instance missing from snapshot"); return FALSE; }
      if(c->disabled || c->pure_cat)
      {
        if(m->enabled || memcmp(m->params, s->bytes, s->size))
        { actor_result("FAIL", "pure-CAT or disabled instance not left disabled and unchanged"); return FALSE; }
        continue;
      }
      void *expected = malloc(s->size);
      if(!expected) { actor_result("FAIL", "allocation failed"); return FALSE; }
      memcpy(expected, s->bytes, s->size);
      *cat_field(m, expected, "illuminant") = DT_ILLUMINANT_PIPE;
      *cat_field(m, expected, "adaptation") = c->expected;
      const gboolean same = !memcmp(m->params, expected, s->size);
      free(expected);
      if(!m->enabled || !same || m->multi_priority != s->multi_priority
         || memcmp(m->blend_params, &s->blend, sizeof(s->blend)))
      { actor_result("FAIL", "authored instance not kept with the pipeline illuminant in its basis"); return FALSE; }
    }
    if(dt_pthread_mutex_trylock(&dev->preview_pipe->busy_mutex)) return TRUE; // retry next tick
    const char *reason = NULL;
    for(int i = 0; i < CASE_COUNT && !reason; i++)
      if(!cases[i].disabled && !cases[i].pure_cat)
      {
        reason = check_cat_piece(dev, &cases[i]);
        if(reason) failed_case = cases[i].label;
      }
    dt_pthread_mutex_unlock(&dev->preview_pipe->busy_mutex);
    if(reason) { actor_result("FAIL", reason); return FALSE; }
    fprintf(stderr, "[nikon-gui-actor] instances activated, undo\n");
    after_count = take_snapshot(dev, after);
    stage = 13; ticks = 0;
    dt_undo_do_undo(darktable.undo, DT_UNDO_HISTORY);
  }
  else if(stage == 13 && status == DT_DEV_PIXELPIPE_VALID && !*nikon)
  {
    if(!equals_snapshot(before, before_count))
    { actor_result("FAIL", "single undo failed to restore every instance"); return FALSE; }
    stage = 14; ticks = 0;
    dt_undo_do_redo(darktable.undo, DT_UNDO_HISTORY);
  }
  else if(stage == 14 && status == DT_DEV_PIXELPIPE_VALID && *nikon)
  {
    if(after_count < 3 || !equals_snapshot(after, after_count))
    { actor_result("FAIL", "single redo failed to restore every instance"); return FALSE; }
    actor_result("PASS", "refusals, pure-CAT disabled, authored instances in five bases, masked, undo redo");
    return FALSE;
  }
  return TRUE;
}

static int port_of(const dt_develop_t *dev, const dt_dev_pixelpipe_t *pipe)
{
  if(!dev || !pipe || dev != darktable.develop) return -1; // dt_dev_image() has its own develop
  return pipe == dev->full.pipe ? PORT_FULL : pipe == dev->preview_pipe ? PORT_PREVIEW : -1;
}
static int port_status(const dt_develop_t *dev, const int port)
{
  return (port == PORT_FULL ? dev->full.pipe : dev->preview_pipe)->status;
}
static gboolean both_status(const dt_develop_t *dev, const int status)
{
  return port_status(dev, PORT_FULL) == status && port_status(dev, PORT_PREVIEW) == status;
}

/* Worker thread, after a failing colorin call: wait while armed. */
static void hold_failed_run(const int port)
{
  g_mutex_lock(&hold_lock);
  if(hold_state[port] == HOLD_ARMED)
  {
    hold_state[port] = HOLD_HELD;
    const gint64 end = g_get_monotonic_time() + 20 * G_TIME_SPAN_SECOND;
    while(hold_state[port] == HOLD_HELD)
      if(!g_cond_wait_until(&hold_cond, &hold_lock, end))
      {
        hold_timeouts++;
        break;
      }
    hold_state[port] = HOLD_IDLE;
  }
  g_mutex_unlock(&hold_lock);
}
static void arm_holds(void)
{
  g_mutex_lock(&hold_lock);
  for(int k = 0; k < PORT_COUNT; k++) hold_state[k] = HOLD_ARMED;
  g_mutex_unlock(&hold_lock);
}
static gboolean holds_reached(void)
{
  g_mutex_lock(&hold_lock);
  const gboolean held = hold_state[PORT_FULL] == HOLD_HELD && hold_state[PORT_PREVIEW] == HOLD_HELD;
  g_mutex_unlock(&hold_lock);
  return held;
}
/* Count from here: the held calls are already counted, so later calls are reruns. */
static void mark_release(void)
{
  for(int k = 0; k < PORT_COUNT; k++)
  {
    release_calls[k] = __atomic_load_n(&port_calls[k], __ATOMIC_ACQUIRE);
    release_commits[k] = __atomic_load_n(&port_commits[k], __ATOMIC_ACQUIRE);
  }
}
static void release_holds(void)
{
  g_mutex_lock(&hold_lock);
  mark_release();
  for(int k = 0; k < PORT_COUNT; k++) hold_state[k] = HOLD_RELEASED;
  g_cond_broadcast(&hold_cond);
  g_mutex_unlock(&hold_lock);
}
static int reruns(const int port)
{
  return __atomic_load_n(&port_calls[port], __ATOMIC_ACQUIRE) - release_calls[port];
}
/* GTK thread, after a release and before any redraw runs: wait until each
 * released job has ended (ERROR, VALID or INVALID) or restarted (calls colorin
 * again). A job that ends in ERROR here is left there by the host. */
static void await_exits(const dt_develop_t *dev)
{
  const gint64 end = g_get_monotonic_time() + 15 * G_TIME_SPAN_SECOND;
  while(g_get_monotonic_time() < end)
  {
    gboolean settled = TRUE;
    for(int k = 0; k < PORT_COUNT; k++)
    {
      const int status = port_status(dev, k);
      if(status != DT_DEV_PIXELPIPE_ERROR && status != DT_DEV_PIXELPIPE_VALID
         && status != DT_DEV_PIXELPIPE_INVALID && reruns(k) == 0)
        settled = FALSE;
    }
    if(settled) return;
    g_usleep(2000);
  }
}
/* A released job has passed its error exit once it reruns colorin or has
 * unlocked its pipe (a job holds the pipe mutex for its whole run). */
static gboolean job_left(dt_dev_pixelpipe_t *pipe, const int port)
{
  if(reruns(port) > 0) return TRUE;
  if(dt_pthread_mutex_trylock(&pipe->mutex)) return FALSE;
  dt_pthread_mutex_unlock(&pipe->mutex);
  return TRUE;
}
/* Signal handler on the GTK thread, inside dt_dev_invalidate_all() and holding
 * no lock: the GLib and pipe-mutex calls below are safe at this point only. */
static void split_trap(int sig, siginfo_t *info, void *context)
{
  (void)sig; (void)context;
  if(info->si_code != TRAP_PERF || split_paused) return;
  split_paused = 1;
  split_timestamp_moved = split_dev->timestamp != split_timestamp_before;
  release_holds();
  dt_dev_pixelpipe_t *pipes[PORT_COUNT] = { split_dev->full.pipe, split_dev->preview_pipe };
  const gint64 end = g_get_monotonic_time() + 10 * G_TIME_SPAN_SECOND;
  gboolean left[PORT_COUNT] = { FALSE, FALSE };
  while(!(left[PORT_FULL] && left[PORT_PREVIEW]))
  {
    for(int k = 0; k < PORT_COUNT; k++)
      if(!left[k]) left[k] = job_left(pipes[k], k);
    if(g_get_monotonic_time() > end) { split_pause_timeouts++; break; }
    g_usleep(1000);
  }
  for(int k = 0; k < PORT_COUNT; k++) split_status_at_resume[k] = port_status(split_dev, k);
}
/* FALSE when the watchpoint cannot be set or did not trap. */
static gboolean split_invalidate(dt_develop_t *dev)
{
  struct sigaction action, previous;
  memset(&action, 0, sizeof(action));
  action.sa_sigaction = split_trap;
  action.sa_flags = SA_SIGINFO;
  sigemptyset(&action.sa_mask);
  if(sigaction(SIGTRAP, &action, &previous)) return FALSE;
  struct perf_event_attr attr;
  memset(&attr, 0, sizeof(attr));
  attr.type = PERF_TYPE_BREAKPOINT;
  attr.size = sizeof(attr);
  attr.bp_type = HW_BREAKPOINT_W;
  attr.bp_addr = (uintptr_t)&dev->preview_pipe->status;
  attr.bp_len = sizeof(dev->preview_pipe->status) == 4 ? HW_BREAKPOINT_LEN_4 : HW_BREAKPOINT_LEN_8;
  attr.sample_period = 1;
  attr.exclude_kernel = 1;
  attr.exclude_hv = 1;
  attr.sigtrap = 1;
  attr.remove_on_exec = 1;
  split_dev = dev;
  split_paused = 0;
  split_timestamp_before = dev->timestamp;
  // this thread only (pid 0, any CPU, not inherited)
  const int fd = syscall(SYS_perf_event_open, &attr, 0, -1, -1, PERF_FLAG_FD_CLOEXEC);
  if(fd < 0)
  {
    fprintf(stderr, "[nikon-gui-actor] split: watchpoint unavailable: %s\n", g_strerror(errno));
    sigaction(SIGTRAP, &previous, NULL);
    return FALSE;
  }
  dt_dev_invalidate_all(dev);
  close(fd);
  sigaction(SIGTRAP, &previous, NULL);
  return split_paused;
}
static void judge(const dt_develop_t *dev, live_case_t *c, const gboolean passed)
{
  for(int k = 0; k < PORT_COUNT; k++)
  {
    c->reruns[k] = reruns(k);
    c->recommits[k] = __atomic_load_n(&port_commits[k], __ATOMIC_ACQUIRE) - release_commits[k];
    c->status[k] = port_status(dev, k);
  }
  c->passed = passed;
}
static void set_green(dt_develop_t *dev, dt_iop_module_t *wb, float *green, int *preset, const float value)
{
  *green = value; *preset = 2;
  dt_dev_add_history_item(dev, wb, TRUE);
  dt_iop_gui_update(wb);
}
static gboolean fail_case(const dt_develop_t *dev, const int index, const char *reason)
{
  judge(dev, &live[index], FALSE);
  actor_result("FAIL", reason);
  return FALSE;
}

static gboolean liveness_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *colorin,
                              dt_iop_module_t *wb, float *red, float *green, int *preset)
{
  const int preview = port_status(dev, PORT_PREVIEW);
  if(stage == 0 && preview == DT_DEV_PIXELPIPE_VALID && !*nikon)
  {
    colorin_order = colorin->iop_order;
    stage = 20; ticks = 0;
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  }
  else if(stage == 20 && *nikon && both_status(dev, DT_DEV_PIXELPIPE_VALID) && stable())
  {
    if(!activation_settings(colorin, wb, red, green, preset))
    { actor_result("FAIL", "activation settings incorrect"); return FALSE; }
    valid_green = *green;
    __atomic_store_n(&zero_watch, 1, __ATOMIC_RELEASE);
    fprintf(stderr, "[nikon-gui-actor] liveness: edit during failing runs\n");
    arm_holds();
    stage = 21; ticks = 0;
    set_green(dev, wb, green, preset, 0.0f);
  }
  else if((stage == 21 || stage == 23 || stage == 26 || stage == 28 || stage == 31 || stage == 33)
          && !holds_reached())
  {
    if(ticks > 80)
      return fail_case(dev, stage == 21 ? LIVE_EDIT : stage == 23 ? LIVE_ZOOM : stage == 26 ? LIVE_INVALIDATE
                            : stage == 28 ? LIVE_NODES : stage == 31 ? LIVE_SPLIT : LIVE_MARK,
                       "failing full and preview runs were not both held");
  }
  else if(stage == 21)
  {
    // the edit lands while both runs are failing, before their jobs end
    set_green(dev, wb, green, preset, valid_green);
    release_holds();
    await_exits(dev);
    stage = 22; ticks = 0;
  }
  else if(stage == 22)
  {
    if(!(both_status(dev, DT_DEV_PIXELPIPE_VALID) && reruns(PORT_FULL) > 0 && reruns(PORT_PREVIEW) > 0))
    {
      if(ticks > 80) return fail_case(dev, LIVE_EDIT, "an edit during failing runs did not rerun and render both");
      return TRUE;
    }
    judge(dev, &live[LIVE_EDIT], TRUE);
    fprintf(stderr, "[nikon-gui-actor] liveness: zoom during failing runs\n");
    arm_holds();
    stage = 23; ticks = 0;
    set_green(dev, wb, green, preset, 0.0f);
  }
  else if(stage == 23)
  {
    // as darkroom's zoom-to-1:1 action, then back to fit as on entry
    dt_dev_zoom_move(&dev->full, DT_ZOOM_1, 0.0f, -1, -1.0f, -1.0f, TRUE);
    zoom_flagged = (dev->full.pipe->changed & DT_DEV_PIPE_ZOOMED) != 0;
    release_holds();
    await_exits(dev);
    if(!zoom_flagged) return fail_case(dev, LIVE_ZOOM, "the zoom request did not mark the full pipe");
    stage = 24; ticks = 0;
  }
  else if(stage == 24 && ticks >= 12)
  {
    if(!both_status(dev, DT_DEV_PIXELPIPE_ERROR) || reruns(PORT_FULL) || reruns(PORT_PREVIEW))
      return fail_case(dev, LIVE_ZOOM, "zoom during failing runs reran or left ERROR");
    // zoom back with the pipes in ERROR, and queue jobs directly
    dt_dev_zoom_move(&dev->full, DT_ZOOM_FIT, 0.0f, 0, -1.0f, -1.0f, TRUE);
    for(int k = 0; k < PORT_COUNT; k++) zoom_calls[k] = __atomic_load_n(&port_calls[k], __ATOMIC_ACQUIRE);
    dt_dev_process_image(dev);
    dt_dev_process_preview(dev);
    stage = 25; ticks = 0;
  }
  else if(stage == 25 && ticks >= 12)
  {
    if(!both_status(dev, DT_DEV_PIXELPIPE_ERROR)
       || __atomic_load_n(&port_calls[PORT_FULL], __ATOMIC_ACQUIRE) != zoom_calls[PORT_FULL]
       || __atomic_load_n(&port_calls[PORT_PREVIEW], __ATOMIC_ACQUIRE) != zoom_calls[PORT_PREVIEW])
      return fail_case(dev, LIVE_ZOOM, "zoom of pipes in ERROR reran them");
    judge(dev, &live[LIVE_ZOOM], TRUE);
    fprintf(stderr, "[nikon-gui-actor] liveness: invalidation during failing runs\n");
    arm_holds();
    stage = 26; ticks = 0;
    dt_dev_invalidate_all(dev);
    dt_control_queue_redraw_center();
  }
  else if(stage == 26)
  {
    // status and timestamp only: no parameter, node or cache change
    dt_dev_invalidate_all(dev);
    release_holds();
    await_exits(dev);
    stage = 27; ticks = 0;
  }
  else if(stage == 27 && ticks >= 12)
  {
    if(!both_status(dev, DT_DEV_PIXELPIPE_ERROR) || reruns(PORT_FULL) < 1 || reruns(PORT_FULL) > 2
       || reruns(PORT_PREVIEW) < 1 || reruns(PORT_PREVIEW) > 2)
      return fail_case(dev, LIVE_INVALIDATE, "an invalidation during failing runs did not rerun colorin once and stop");
    judge(dev, &live[LIVE_INVALIDATE], TRUE);
    fprintf(stderr, "[nikon-gui-actor] liveness: nodes request during failing runs\n");
    arm_holds();
    stage = 28; ticks = 0;
    dt_dev_invalidate_all(dev);
    dt_control_queue_redraw_center();
  }
  else if(stage == 28)
  {
    dt_dev_pixelpipe_t *pipes[PORT_COUNT] = { dev->full.pipe, dev->preview_pipe };
    for(int k = 0; k < PORT_COUNT; k++)
    {
      dt_dev_pixelpipe_set_shutdown(pipes[k], DT_DEV_PIXELPIPE_STOP_NODES);
      live[LIVE_NODES].stop_word[k] = dt_atomic_get_int(&pipes[k]->shutdown);
    }
    dt_dev_pixelpipe_rebuild(dev);
    release_holds();
    await_exits(dev);
    stage = 29; ticks = 0;
  }
  else if(stage == 29 && ticks >= 12)
  {
    const live_case_t *c = &live[LIVE_NODES];
    const int full_commits = __atomic_load_n(&port_commits[PORT_FULL], __ATOMIC_ACQUIRE) - release_commits[PORT_FULL];
    const int preview_commits_now = __atomic_load_n(&port_commits[PORT_PREVIEW], __ATOMIC_ACQUIRE)
                                    - release_commits[PORT_PREVIEW];
    if(!both_status(dev, DT_DEV_PIXELPIPE_ERROR) || reruns(PORT_FULL) < 1 || reruns(PORT_PREVIEW) < 1
       || full_commits < 1 || preview_commits_now < 1)
    {
      if(ticks > 80) return fail_case(dev, LIVE_NODES, "a nodes request during failing runs did not rebuild and rerun");
      return TRUE;
    }
    if(c->stop_word[PORT_FULL] != DT_DEV_PIXELPIPE_STOP_ERROR
       || c->stop_word[PORT_PREVIEW] != DT_DEV_PIXELPIPE_STOP_ERROR)
      return fail_case(dev, LIVE_NODES, "a NODES stop replaced the terminal error");
    judge(dev, &live[LIVE_NODES], TRUE);
    fprintf(stderr, "[nikon-gui-actor] liveness: invalidation paused after its status write\n");
    arm_holds();
    stage = 31; ticks = 0;
    dt_dev_invalidate_all(dev);
    dt_control_queue_redraw_center();
  }
  else if(stage == 31)
  {
    // the jobs end while the invalidation is half done; its caller then redraws
    if(!split_invalidate(dev))
      return fail_case(dev, LIVE_SPLIT, "the invalidation could not be paused at its status write");
    dt_control_queue_redraw_center();
    stage = 32; ticks = 0;
  }
  else if(stage == 32 && ticks >= 12)
  {
    // a lost write is not fatal here, so the control run also reaches the next case
    const gboolean kept = both_status(dev, DT_DEV_PIXELPIPE_ERROR) && reruns(PORT_FULL) >= 1
                          && reruns(PORT_FULL) <= 2 && reruns(PORT_PREVIEW) >= 1 && reruns(PORT_PREVIEW) <= 2
                          && !split_pause_timeouts;
    judge(dev, &live[LIVE_SPLIT], kept);
    fprintf(stderr, "[nikon-gui-actor] liveness: status-only request during failing runs\n");
    arm_holds();
    stage = 33; ticks = 0;
    dt_dev_invalidate_all(dev);
    dt_control_queue_redraw_center();
  }
  else if(stage == 33)
  {
    // as darkroom and the color pickers do: status and a redraw, no timestamp
    dev->preview_pipe->status = DT_DEV_PIXELPIPE_DIRTY;
    dt_control_queue_redraw_center();
    release_holds();
    await_exits(dev);
    stage = 34; ticks = 0;
  }
  else if(stage == 34 && ticks >= 12)
  {
    judge(dev, &live[LIVE_MARK], both_status(dev, DT_DEV_PIXELPIPE_ERROR) && reruns(PORT_FULL) == 0
                                 && reruns(PORT_PREVIEW) >= 1 && reruns(PORT_PREVIEW) <= 2);
    fprintf(stderr, "[nikon-gui-actor] liveness: recovery\n");
    mark_release();
    stage = 30; ticks = 0;
    set_green(dev, wb, green, preset, valid_green);
  }
  else if(stage == 30)
  {
    if(!(both_status(dev, DT_DEV_PIXELPIPE_VALID) && reruns(PORT_FULL) > 0 && reruns(PORT_PREVIEW) > 0))
    {
      if(ticks > 80) return fail_case(dev, LIVE_RECOVERY, "valid white balance did not render both pipes");
      return TRUE;
    }
    judge(dev, &live[LIVE_RECOVERY], TRUE);
    if(hold_timeouts) { actor_result("FAIL", "a held run timed out"); return FALSE; }
    if(!live[LIVE_SPLIT].passed)
    { actor_result("FAIL", "an invalidation paused after its status write was lost"); return FALSE; }
    if(!live[LIVE_MARK].passed)
    { actor_result("FAIL", "a status-only request during failing runs was lost"); return FALSE; }
    if(__atomic_load_n(&zero_inputs[PORT_FULL], __ATOMIC_ACQUIRE)
       || __atomic_load_n(&zero_inputs[PORT_PREVIEW], __ATOMIC_ACQUIRE))
    { actor_result("FAIL", "a module after colorin received zero-filled input"); return FALSE; }
    if(!__atomic_load_n(&downstream_inputs[PORT_FULL], __ATOMIC_ACQUIRE)
       || !__atomic_load_n(&downstream_inputs[PORT_PREVIEW], __ATOMIC_ACQUIRE))
    { actor_result("FAIL", "no module after colorin was observed in both pipes"); return FALSE; }
    actor_result("PASS", "edit, zoom, invalidation, nodes request, paused invalidation and status request "
                         "during failing full and preview runs; no zero-filled input after colorin");
    return FALSE;
  }
  return TRUE;
}

/* Save only samples captured after this step's edit. */
static gboolean version9_judge(const dt_develop_t *dev, const int index)
{
  version9_step_t *s = &version9_steps[index];
  s->passed = TRUE;
  g_mutex_lock(&downstream_lock);
  for(int k = 0; k < PORT_COUNT; k++)
  {
    s->reruns[k] = reruns(k);
    s->recommits[k] = __atomic_load_n(&port_commits[k], __ATOMIC_ACQUIRE) - release_commits[k];
    s->status[k] = port_status(dev, k);
    s->live[k] = version9_latest[k];
    s->passed &= s->live[k].call > release_calls[k];
  }
  g_mutex_unlock(&downstream_lock);
  return s->passed;
}
static gboolean version9_fail(const int index, const char *reason)
{
  version9_steps[index].passed = FALSE;
  version9_failed = version9_steps[index].label;
  actor_result("FAIL", reason);
  return FALSE;
}
static void version9_set_wb(dt_develop_t *dev, dt_iop_module_t *wb, float *red, int *preset, const float value,
                            const int source)
{
  *red = value; *preset = source;
  dt_dev_add_history_item(dev, wb, TRUE);
  dt_iop_gui_update(wb);
}
static void version9_enable_wb(dt_develop_t *dev, dt_iop_module_t *wb, const gboolean enabled)
{
  wb->enabled = enabled;
  dt_dev_add_history_item(dev, wb, enabled);
  dt_iop_gui_update(wb);
}
static gboolean version9_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *colorin,
                              dt_iop_module_t *wb, float *red, float *green, int *preset)
{
  if(!dev->full.pipe) return TRUE;
  if(stage == 0)
  {
    if(port_status(dev, PORT_PREVIEW) != DT_DEV_PIXELPIPE_VALID || *nikon) return TRUE;
    colorin_order = colorin->iop_order;
    mark_release();
    __atomic_store_n(&version9_probe_request, 1, __ATOMIC_RELEASE);
    stage = 50; ticks = 0;
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
    return TRUE;
  }

  const int index = stage - 50;
  if(index < 0 || index >= VERSION9_STEPS) return FALSE;
  if(!both_status(dev, DT_DEV_PIXELPIPE_VALID) || reruns(PORT_FULL) < 1 || reruns(PORT_PREVIEW) < 1
     || !stable() || !version9_judge(dev, index))
  {
    if(ticks > 80) return version9_fail(index, "both pipes did not produce live colorin samples");
    return TRUE;
  }

  if(index == VERSION9_AS_SHOT)
  {
    if(!activation_settings(colorin, wb, red, green, preset))
      return version9_fail(index, "activation settings incorrect");
    if(__atomic_load_n(&version9_probe_result, __ATOMIC_ACQUIRE) != 1)
      return version9_fail(index, "the no-commit or non-finite white-balance probe failed");
    version9_red = *red; version9_preset = *preset;
    __atomic_store_n(&zero_watch, 1, __ATOMIC_RELEASE);
  }
  if((index == VERSION9_CHANGED || index == VERSION9_DISABLED) && !version9_flush_caches(dev))
  {
    if(ticks > 80) return version9_fail(index, "could not flush both idle pixelpipe caches");
    return TRUE;
  }
  if(index == VERSION9_ENABLED)
  {
    if(__atomic_load_n(&zero_inputs[PORT_FULL], __ATOMIC_ACQUIRE)
       || __atomic_load_n(&zero_inputs[PORT_PREVIEW], __ATOMIC_ACQUIRE))
      return version9_fail(index, "a module after colorin received zero-filled input");
    if(!__atomic_load_n(&downstream_inputs[PORT_FULL], __ATOMIC_ACQUIRE)
       || !__atomic_load_n(&downstream_inputs[PORT_PREVIEW], __ATOMIC_ACQUIRE))
      return version9_fail(index, "no module after colorin was observed in both pipes");
    actor_result("PASS", "version-9 live WB samples and no-commit probe captured");
    return FALSE;
  }

  mark_release();
  stage++; ticks = 0;
  switch(index)
  {
    case VERSION9_AS_SHOT: version9_set_wb(dev, wb, red, preset, version9_red * 1.1f, 2); break;
    case VERSION9_CHANGED: version9_set_wb(dev, wb, red, preset, version9_red, version9_preset); break;
    case VERSION9_RESTORED: version9_enable_wb(dev, wb, FALSE); break;
    case VERSION9_DISABLED: version9_enable_wb(dev, wb, TRUE); break;
  }
  return TRUE;
}

static gboolean refused_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, const int status)
{
  static history_state_t state;
  if(stage == 0 && status == DT_DEV_PIXELPIPE_VALID && !*nikon && stable())
  {
    before_count = take_snapshot(dev, before);
    if(before_count < 2) { actor_result("FAIL", "cannot snapshot initial history"); return FALSE; }
    state = history_state(dev);
    fprintf(stderr, "[nikon-gui-actor] refused: activate\n");
    stage = 60; ticks = 0;
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  }
  else if(stage == 60 && ticks >= 12)
  {
    const history_state_t now = history_state(dev);
    if(*nikon || gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(button)) || !equals_snapshot(before, before_count)
       || now.items != state.items || now.end != state.end || now.undo != state.undo)
    { actor_result("FAIL", "activation on an unadmitted camera changed history or parameters"); return FALSE; }
    actor_result("PASS", "activation refused; history, undo list and parameters unchanged");
    return FALSE;
  }
  return TRUE;
}

static gboolean failing_open_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *wb,
                                  float *green, int *preset, const gboolean save)
{
  if(!dev->full.pipe) return TRUE;
  if(save)
  {
    if(stage == 0 && port_status(dev, PORT_PREVIEW) == DT_DEV_PIXELPIPE_VALID && !*nikon)
    {
      stage = 70; ticks = 0;
      gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
    }
    else if(stage == 70 && *nikon && both_status(dev, DT_DEV_PIXELPIPE_VALID) && stable())
    {
      stage = 71; ticks = 0;
      set_green(dev, wb, green, preset, 0.0f);
    }
    else if(stage == 71 && both_status(dev, DT_DEV_PIXELPIPE_ERROR) && ticks >= 8)
    {
      actor_result("PASS", "left an edit that fails in the history");
      return FALSE;
    }
    return TRUE;
  }
  dt_dev_pixelpipe_t *const pipes[PORT_COUNT] = { dev->full.pipe, dev->preview_pipe };
  if(stage == 0)
  {
    if(!both_status(dev, DT_DEV_PIXELPIPE_ERROR))
    {
      if(ticks > 200)
      { actor_result("FAIL", "the failing edit did not leave both pipes in ERROR on opening"); return FALSE; }
      return TRUE;
    }
    for(int k = 0; k < PORT_COUNT; k++) open_calls[k] = __atomic_load_n(&port_calls[k], __ATOMIC_ACQUIRE);
    stage = 75; ticks = 0;
  }
  else if(stage == 75)
  {
    // each redraw would start the job again if it still counted as loading
    dt_control_queue_redraw_center();
    if(ticks < OPEN_SETTLE_TICKS) return TRUE;
    gboolean rested = both_status(dev, DT_DEV_PIXELPIPE_ERROR);
    for(int k = 0; k < PORT_COUNT; k++)
    {
      open_loading[k] = pipes[k]->loading;
      open_calls[k] = __atomic_load_n(&port_calls[k], __ATOMIC_ACQUIRE) - open_calls[k];
      rested &= !open_loading[k] && !open_calls[k];
    }
    open_controls = *nikon && gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(button));
    if(!rested) { actor_result("FAIL", "a failing edit renders again after opening"); return FALSE; }
    if(!open_controls) { actor_result("FAIL", "the module controls do not show the opened edit"); return FALSE; }
    mark_release();
    stage = 76; ticks = 0;
    set_green(dev, wb, green, preset, 1.0f);
  }
  else if(stage == 76)
  {
    if(both_status(dev, DT_DEV_PIXELPIPE_VALID) && reruns(PORT_FULL) > 0 && reruns(PORT_PREVIEW) > 0)
    {
      actor_result("PASS", "a failing edit opens, both pipes rest in ERROR and an edit recovers them");
      return FALSE;
    }
    if(ticks > 80)
    { actor_result("FAIL", "a valid white balance did not recover the opened edit"); return FALSE; }
  }
  return TRUE;
}

static void compare_begin(void)
{
  compare_before[0] = __atomic_load_n(&image_requests, __ATOMIC_ACQUIRE);
  compare_before[1] = __atomic_load_n(&image_calls, __ATOMIC_ACQUIRE);
  compare_before[2] = __atomic_load_n(&image_failures, __ATOMIC_ACQUIRE);
  mark_release();
  stage++; ticks = 0;
}
static const compare_step_t *compare_end(const int index)
{
  compare_step_t *s = &compare_steps[index];
  s->requests = __atomic_load_n(&image_requests, __ATOMIC_ACQUIRE) - compare_before[0];
  s->calls = __atomic_load_n(&image_calls, __ATOMIC_ACQUIRE) - compare_before[1];
  s->failures = __atomic_load_n(&image_failures, __ATOMIC_ACQUIRE) - compare_before[2];
  for(int k = 0; k < PORT_COUNT; k++) s->live_reruns[k] = reruns(k);
  return s;
}
static gboolean compare_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *wb,
                             float *green, int *preset)
{
  if(!dev->full.pipe) return TRUE;
  dt_lib_module_t *snapshots = darktable.lib->proxy.snapshots.module;
  dt_iop_module_t *exposure = find_module(dev, "exposure");
  if(stage && ticks > 120) { actor_result("FAIL", "a history compare stage timed out"); return FALSE; }
  if(stage == 0)
  {
    if(port_status(dev, PORT_PREVIEW) != DT_DEV_PIXELPIPE_VALID || *nikon) return TRUE;
    if(!snapshots || !darktable.lib->proxy.snapshots.compare_history || !exposure)
    { actor_result("FAIL", "no history compare or exposure module"); return FALSE; }
    stage = 80; ticks = 0;
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  }
  else if(stage == 80 && *nikon && both_status(dev, DT_DEV_PIXELPIPE_VALID) && stable())
  {
    valid_green = *green;
    stage = 81; ticks = 0;
    set_green(dev, wb, green, preset, 0.0f);
    failing_end = dev->history_end;
    // another module's item, or the next white balance edit would replace this one
    float *ev = exposure->so->get_p(exposure->params, "exposure");
    *ev += 0.5f;
    dt_dev_add_history_item(dev, exposure, TRUE);
  }
  else if(stage == 81 && both_status(dev, DT_DEV_PIXELPIPE_ERROR) && ticks >= 8)
  {
    stage = 82; ticks = 0;
    set_green(dev, wb, green, preset, valid_green);
    good_end = dev->history_end;
  }
  else if(stage == 82 && both_status(dev, DT_DEV_PIXELPIPE_VALID) && stable())
  {
    if(good_end < failing_end + 2) { actor_result("FAIL", "the history does not hold both steps"); return FALSE; }
    compare_begin();
    darktable.lib->proxy.snapshots.compare_history(snapshots, failing_end);
  }
  else if(stage == 83 && ticks >= COMPARE_TICKS)
  {
    const compare_step_t *s = compare_end(COMPARE_FAILING);
    if(s->calls != 1 || s->failures != 1 || s->requests < 4 || !both_status(dev, DT_DEV_PIXELPIPE_VALID))
    { actor_result("FAIL", "a failing step was not rendered exactly once while it stayed selected"); return FALSE; }
    compare_begin();
    dt_dev_zoom_move(&dev->full, DT_ZOOM_1, 0.0f, -1, -1.0f, -1.0f, TRUE);
  }
  else if(stage == 84 && ticks >= COMPARE_TICKS)
  {
    const compare_step_t *s = compare_end(COMPARE_ZOOM);
    if(s->calls != 1 || s->failures != 1 || !both_status(dev, DT_DEV_PIXELPIPE_VALID))
    { actor_result("FAIL", "a failing step was not rendered once for a new view"); return FALSE; }
    compare_begin();
    set_green(dev, wb, green, preset, valid_green * 0.95f);
  }
  else if(stage == 85 && ticks >= COMPARE_TICKS)
  {
    const compare_step_t *s = compare_end(COMPARE_LIVE_EDIT);
    if(s->calls || s->live_reruns[PORT_FULL] < 1 || s->live_reruns[PORT_PREVIEW] < 1
       || !both_status(dev, DT_DEV_PIXELPIPE_VALID) || !darktable.lib->proxy.snapshots.enabled)
    { actor_result("FAIL", "the live edit did not render alone beside a failing step"); return FALSE; }
    compare_begin();
    darktable.lib->proxy.snapshots.compare_history(snapshots, good_end);
  }
  else if(stage == 86 && ticks >= COMPARE_TICKS)
  {
    const compare_step_t *s = compare_end(COMPARE_GOOD);
    if(s->calls < 1 || s->failures || s->requests > s->calls + 1)
    { actor_result("FAIL", "a good step did not render and stay"); return FALSE; }
    darktable.lib->proxy.snapshots.compare_history(snapshots, good_end); // the same step again ends it
    if(darktable.lib->proxy.snapshots.enabled) { actor_result("FAIL", "history compare did not end"); return FALSE; }
    actor_result("PASS", "a failing history step renders once per view beside the live edit; a good one renders");
    return FALSE;
  }
  return TRUE;
}

/* Count the requests history compare and snapshots make of the core. */
dt_frame_t *dt_dev_image(const dt_imgid_t imgid, const size_t width, const size_t height, const gboolean fit,
                         const int history_end, const int snapshot_id, GList *module_filter_out, const int devid,
                         const gboolean finalscale, const dt_display_output_t *output)
{
  static __typeof__(&dt_dev_image) real_image;
  if(!real_image) real_image = dlsym(RTLD_NEXT, "dt_dev_image");
  if(!real_image) abort();
  if(snapshot_id != -1) __atomic_add_fetch(&image_requests, 1, __ATOMIC_ACQ_REL);
  return real_image(imgid, width, height, fit, history_end, snapshot_id, module_filter_out, devid, finalscale, output);
}

static gboolean actor_tick(gpointer unused)
{
  (void)unused;
  if(++ticks > 480) { actor_result("FAIL", "actor timed out"); return G_SOURCE_REMOVE; }
  dt_develop_t *dev = darktable.develop;
  if(!dev || !dev->gui_attached || !dt_is_valid_imgid(dev->image_storage.id) || !dev->preview_pipe)
    return G_SOURCE_CONTINUE;
  dt_iop_module_t *colorin = find_module(dev, "colorin"), *wb = find_module(dev, "temperature");
  if(!colorin || !colorin->widget || !wb || !colorin->params || !wb->params) return G_SOURCE_CONTINUE;
  GtkWidget *button = find_toggle(colorin->widget);
  gboolean *nikon = colorin->so->get_p(colorin->params, "nikon_scene");
  float *red = wb->so->get_p(wb->params, "red"), *green = wb->so->get_p(wb->params, "green");
  int *preset = wb->so->get_p(wb->params, "preset");
  if(!button || !nikon || !red || !green || !preset) return G_SOURCE_CONTINUE;
  const int status = dev->preview_pipe->status;
  if(scenario("liveness"))
    return liveness_tick(dev, button, nikon, colorin, wb, red, green, preset)
           ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(scenario("instances"))
    return instances_tick(dev, button, nikon, colorin, wb, red, green, preset, status)
           ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(scenario("version9"))
    return version9_tick(dev, button, nikon, colorin, wb, red, green, preset) ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(scenario("failing_save") || scenario("failing_open"))
    return failing_open_tick(dev, button, nikon, wb, green, preset, scenario("failing_save"))
           ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(scenario("compare"))
    return compare_tick(dev, button, nikon, wb, green, preset) ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(scenario("refused"))
    return refused_tick(dev, button, nikon, status) ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(stage == 0 && status == DT_DEV_PIXELPIPE_VALID)
  {
    if(getenv("NIKON_GUI_RELOAD"))
    {
      int *work = colorin->so->get_p(colorin->params, "type_work");
      if(!*nikon || !work || *work != DT_COLORSPACE_LIN_REC2020 || !wb->enabled
         || __atomic_load_n(&preview_calls, __ATOMIC_RELAXED) < 1)
      { actor_result("FAIL", "reloaded Nikon history not active and rendered"); return G_SOURCE_REMOVE; }
      actor_result("PASS", "saved Nikon history reloaded and rendered");
      return G_SOURCE_REMOVE;
    }
    if(*nikon) { actor_result("FAIL", "Nikon unexpectedly active at start"); return G_SOURCE_REMOVE; }
    int count;
    stock_cat = only_enabled_cat(dev, &count);
    if(count != 1 || !stock_defaults(stock_cat))
    { actor_result("FAIL", "expected one auto-applied color calibration instance at its defaults"); return G_SOURCE_REMOVE; }
    before_count = take_snapshot(dev, before);
    if(before_count < 3) { actor_result("FAIL", "cannot snapshot initial history"); return G_SOURCE_REMOVE; }
    fprintf(stderr, "[nikon-gui-actor] stage0 activate\n");
    stage = 1; ticks = 0;
    colorin_order = colorin->iop_order;
    __atomic_store_n(&downstream_arm, 1, __ATOMIC_RELEASE);
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), TRUE);
  }
  else if(stage == 1 && status == DT_DEV_PIXELPIPE_VALID && *nikon)
  {
    if(!activation_settings(colorin, wb, red, green, preset))
    { actor_result("FAIL", "activation settings incorrect"); return G_SOURCE_REMOVE; }
    const snapshot_t *s = snapshot_of(before, before_count, stock_cat);
    if(!s || stock_cat->enabled || memcmp(stock_cat->params, s->bytes, s->size))
    { actor_result("FAIL", "stock pure-CAT instance not disabled unchanged"); return G_SOURCE_REMOVE; }
    g_mutex_lock(&downstream_lock);
    const int equal = downstream_equal, differ = downstream_differ;
    g_mutex_unlock(&downstream_lock);
    if(!equal && !differ) return G_SOURCE_CONTINUE;
    if(differ) { actor_result("FAIL", "downstream input differs from Nikon colorin output"); return G_SOURCE_REMOVE; }
    __atomic_store_n(&downstream_arm, 0, __ATOMIC_RELEASE);
    fprintf(stderr, "[nikon-gui-actor] stage1 activated, undo\n");
    after_count = take_snapshot(dev, after);
    stage = 2; ticks = 0;
    dt_undo_do_undo(darktable.undo, DT_UNDO_HISTORY);
  }
  else if(stage == 2 && status == DT_DEV_PIXELPIPE_VALID && !*nikon)
  {
    if(!equals_snapshot(before, before_count))
    { actor_result("FAIL", "single undo failed to restore initial parameters"); return G_SOURCE_REMOVE; }
    fprintf(stderr, "[nikon-gui-actor] stage2 undo done, redo\n");
    stage = 3; ticks = 0;
    dt_undo_do_redo(darktable.undo, DT_UNDO_HISTORY);
  }
  else if(stage == 3 && status == DT_DEV_PIXELPIPE_VALID && *nikon)
  {
    if(after_count < 3 || !equals_snapshot(after, after_count))
    { actor_result("FAIL", "single redo failed to restore activated parameters"); return G_SOURCE_REMOVE; }
    if(!stable()) return G_SOURCE_CONTINUE;
    saved_commit = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
    saved_calls = __atomic_load_n(&preview_calls, __ATOMIC_RELAXED);
    __atomic_store_n(&direct_request, 1, __ATOMIC_RELAXED);
    *red = *red * 1.1f; expected_red = *red; *preset = 2;
    stage = 4; ticks = 0;
    dt_dev_add_history_item(dev, wb, TRUE);
    dt_iop_gui_update(wb);
  }
  else if(stage == 4 && status == DT_DEV_PIXELPIPE_VALID
          && __atomic_load_n(&preview_calls, __ATOMIC_RELAXED) > saved_calls)
  {
    if(__atomic_load_n(&direct_result, __ATOMIC_ACQUIRE) != 1)
    { actor_result("FAIL", "same-piece WB refresh probe failed"); return G_SOURCE_REMOVE; }
    observed_recommit = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED) != saved_commit;
    int bits = __atomic_load_n(&preview_wb_red_bits, __ATOMIC_RELAXED);
    float actual_red; memcpy(&actual_red, &bits, sizeof(actual_red));
    if(fabsf(actual_red - expected_red) > 1e-6f)
    { actor_result("FAIL", "WB edit did not reach preview descriptor"); return G_SOURCE_REMOVE; }
    valid_green = *green; *green = 0.0f; *preset = 2;
    stage = 5; ticks = 0;
    dt_dev_add_history_item(dev, wb, TRUE);
    dt_iop_gui_update(wb);
  }
  else if(stage == 5 && status == DT_DEV_PIXELPIPE_ERROR)
  {
    error_calls = __atomic_load_n(&preview_calls, __ATOMIC_RELAXED);
    if(dev->full.widget) gtk_widget_queue_draw(dev->full.widget);
    stage = 6; ticks = 0;
  }
  else if(stage == 6 && status == DT_DEV_PIXELPIPE_ERROR && ticks >= 12)
  {
    if(__atomic_load_n(&preview_calls, __ATOMIC_RELAXED) != error_calls)
    { actor_result("FAIL", "terminal error rerendered on redraw"); return G_SOURCE_REMOVE; }
    *green = valid_green; *preset = 2;
    stage = 7; ticks = 0;
    dt_dev_add_history_item(dev, wb, TRUE);
    dt_iop_gui_update(wb);
  }
  else if(stage == 7 && status == DT_DEV_PIXELPIPE_VALID
          && __atomic_load_n(&preview_calls, __ATOMIC_RELAXED) > error_calls)
  {
    actor_result("PASS", "activation disables pure CAT, downstream identity, undo redo WB refresh error redraw recovery");
    return G_SOURCE_REMOVE;
  }
  return G_SOURCE_CONTINUE;
}
static void wrapped_gui_init(dt_iop_module_t *self)
{
  fprintf(stderr, "[nikon-gui-actor] gui_init enter\n");
  original_gui(self);
  fprintf(stderr, "[nikon-gui-actor] gui_init complete\n");
  if(!actor_timer) actor_timer = g_timeout_add(250, actor_tick, NULL);
}
static void wrapped_commit(dt_iop_module_t *self, dt_iop_params_t *p,
                           dt_dev_pixelpipe_t *pipe, dt_dev_pixelpipe_iop_t *piece)
{
  if(self->dev && pipe == self->dev->preview_pipe) __atomic_add_fetch(&preview_commits, 1, __ATOMIC_RELAXED);
  const int port = port_of(self->dev, pipe);
  if(port >= 0) __atomic_add_fetch(&port_commits[port], 1, __ATOMIC_ACQ_REL);
  if(port >= 0)
  {
    const gboolean *nikon = self->so->get_p(p, "nikon_scene");
    __atomic_store_n(&version9_nikon[port], nikon && *nikon, __ATOMIC_RELEASE);
  }
  original_commit(self, p, pipe, piece);
}
static gchar *buffer_hash(const void *buffer, const dt_iop_roi_t *roi)
{
  if(!buffer || !roi || roi->width <= 0 || roi->height <= 0) return NULL;
  return g_compute_checksum_for_data(G_CHECKSUM_SHA256, buffer,
                                     (gsize)roi->width * roi->height * 4 * sizeof(float));
}
/* One pixel through the real preview piece and its prepared state, without a
 * commit. The changed and disabled white balance prepare the shared state again
 * for the manual context; the restored as-shot white balance prepares it back.
 * A shadow pipe would take a terminal error so the real pipe runs on, and a
 * shadow module without GUI data sets no trouble message. */
static void version9_probe(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece, const dt_iop_roi_t *a)
{
  version9_probe_commits[0] = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
  dt_iop_module_t shadow_module = *self;
  shadow_module.gui_data = NULL;
  dt_dev_pixelpipe_t shadow_pipe = *piece->pipe;
  dt_dev_pixelpipe_iop_t shadow = *piece;
  shadow.pipe = &shadow_pipe;
  shadow.module = &shadow_module;
  float pixel[4] __attribute__((aligned(64))) = { 0.3f, 0.2f, 0.1f, 0.625f };
  float result[VERSION9_PROBES][4] __attribute__((aligned(64)));
  dt_iop_roi_t one = *a;
  one.width = one.height = 1;
  for(int k = 0; k < VERSION9_PROBES; k++)
  {
    shadow.dsc_in = piece->dsc_in;
    if(k == VERSION9_PROBE_CHANGED) shadow.dsc_in.temperature.coeffs[0] *= 1.1f;
    if(k == VERSION9_PROBE_DISABLED) shadow.dsc_in.temperature.enabled = FALSE;
    dt_atomic_set_int(&shadow_pipe.shutdown, DT_DEV_PIXELPIPE_PROCESSING);
    memset(result[k], 0x7f, sizeof(result[k]));
    original_process(&shadow_module, &shadow, pixel, result[k], &one, &one);
    version9_probe_shutdown[k] = dt_atomic_get_int(&shadow_pipe.shutdown);
    memcpy(version9_probe_out[k], result[k], sizeof(result[k]));
  }
  version9_probe_commits[1] = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
  gboolean pass = version9_probe_commits[1] == version9_probe_commits[0]
                  && !pipe_stopped(piece->pipe)
                  /* the same selection, so the same state and output */
                  && !memcmp(result[VERSION9_PROBE_AS_SHOT], result[VERSION9_PROBE_RESTORED], sizeof(result[0]))
                  && !memcmp(result[VERSION9_PROBE_CHANGED], result[VERSION9_PROBE_DISABLED], sizeof(result[0]));
  for(int k = 0; k < VERSION9_PROBES; k++)
    pass = pass && version9_probe_shutdown[k] == DT_DEV_PIXELPIPE_PROCESSING && isfinite(result[k][0])
           && isfinite(result[k][1]) && isfinite(result[k][2]) && !memcmp(&result[k][3], &pixel[3], sizeof(float));
  pass &= version9_check_wb_edges(original_process, &shadow_module, &shadow, pixel,
                                  result[VERSION9_PROBE_DISABLED], &one);
  __atomic_store_n(&version9_probe_result, pass ? 1 : -1, __ATOMIC_RELEASE);
}
static void wrapped_process(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece,
                            const void *in, void *out, const dt_iop_roi_t *a, const dt_iop_roi_t *b)
{
  const gboolean preview = self->dev && piece->pipe == self->dev->preview_pipe;
  const int port = port_of(self->dev, piece->pipe);
  original_process(self, piece, in, out, a, b);
  if(port >= 0 && scenario("version9") && __atomic_load_n(&version9_nikon[port], __ATOMIC_ACQUIRE)
     && !pipe_stopped(piece->pipe))
  {
    version9_live_t captured;
    version9_sample_live(&captured, piece, __atomic_load_n(&port_calls[port], __ATOMIC_RELAXED) + 1, in, out, a);
    g_mutex_lock(&downstream_lock);
    version9_latest[port] = captured;
    g_mutex_unlock(&downstream_lock);
    if(port == PORT_PREVIEW && __atomic_exchange_n(&version9_probe_request, 0, __ATOMIC_ACQ_REL))
      version9_probe(self, piece, a);
  }
  if(preview && __atomic_load_n(&downstream_arm, __ATOMIC_ACQUIRE) && piece->dsc_out.cst == IOP_CS_RGB
     && !pipe_stopped(piece->pipe))
  {
    gchar *hash = buffer_hash(out, b);
    g_mutex_lock(&downstream_lock);
    if(hash) g_strlcpy(colorin_hash, hash, sizeof(colorin_hash));
    g_mutex_unlock(&downstream_lock);
    g_free(hash);
    __atomic_store_n(&downstream_await, 1, __ATOMIC_RELEASE);
  }
  if(preview && __atomic_exchange_n(&direct_request, 0, __ATOMIC_RELAXED)
     && !pipe_stopped(piece->pipe))
  {
    /* Same real piece, no commit: select two retained Q9 pairs, then restore
     * the original descriptor and prepared state before the host continues. */
    const int commits_before = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
    direct_commits_before = commits_before;
    const dt_iop_buffer_dsc_t saved = piece->dsc_in;
    float pixel[4] __attribute__((aligned(64))) = { 0.8f, 0.15f, 0.4f, 1.0f };
    float first[4] __attribute__((aligned(64))), second[4] __attribute__((aligned(64)));
    float replay[4] __attribute__((aligned(64))), restored[4] __attribute__((aligned(64)));
    dt_iop_roi_t one = *a; one.width = one.height = 1;
    piece->dsc_in.temperature.enabled = TRUE;
    piece->dsc_in.temperature.coeffs[0] = 927.0f/512.0f;
    piece->dsc_in.temperature.coeffs[1] = 1.0f;
    piece->dsc_in.temperature.coeffs[2] = 642.0f/512.0f;
    original_process(self, piece, pixel, first, &one, &one);
    piece->dsc_in.temperature.coeffs[0] = 878.0f/512.0f;
    piece->dsc_in.temperature.coeffs[2] = 890.0f/512.0f;
    original_process(self, piece, pixel, second, &one, &one);
    piece->dsc_in.temperature.coeffs[0] = 927.0f/512.0f;
    piece->dsc_in.temperature.coeffs[2] = 642.0f/512.0f;
    original_process(self, piece, pixel, replay, &one, &one);
    piece->dsc_in = saved;
    original_process(self, piece, pixel, restored, &one, &one);
    const gboolean pass = memcmp(first, second, sizeof(first)) != 0
      && !memcmp(first, replay, sizeof(first))
      && __atomic_load_n(&preview_commits, __ATOMIC_RELAXED) == commits_before
      && !pipe_stopped(piece->pipe);
    memcpy(direct_first, first, sizeof(first));
    memcpy(direct_second, second, sizeof(second));
    memcpy(direct_replay, replay, sizeof(replay));
    direct_commits_after = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
    __atomic_store_n(&direct_result, pass ? 1 : -1, __ATOMIC_RELEASE);
  }
  if(preview)
  {
    int bits; memcpy(&bits, &piece->dsc_in.temperature.coeffs[0], sizeof(bits));
    __atomic_store_n(&preview_wb_red_bits, bits, __ATOMIC_RELAXED);
    __atomic_add_fetch(&preview_calls, 1, __ATOMIC_RELAXED);
  }
  if(self->dev && self->dev != darktable.develop && self->dev->snapshot_id != -1)
  {
    __atomic_add_fetch(&image_calls, 1, __ATOMIC_ACQ_REL);
    if(dt_atomic_get_int(&piece->pipe->shutdown) == DT_DEV_PIXELPIPE_STOP_ERROR)
      __atomic_add_fetch(&image_failures, 1, __ATOMIC_ACQ_REL);
  }
  if(port >= 0)
  {
    __atomic_add_fetch(&port_calls[port], 1, __ATOMIC_ACQ_REL);
    if(dt_atomic_get_int(&piece->pipe->shutdown) == DT_DEV_PIXELPIPE_STOP_ERROR) hold_failed_run(port);
  }
}
static void wrapped_plugin_process(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece,
                                   const void *in, void *out, const dt_iop_roi_t *a, const dt_iop_roi_t *b)
{
  process_fn original = NULL;
  const int n = __atomic_load_n(&plugin_count, __ATOMIC_ACQUIRE);
  for(int i = 0; i < n && !original; i++)
    if(plugins[i].module == self->so->module) original = plugins[i].process;
  if(self->dev && piece->pipe == self->dev->preview_pipe && self->iop_order > colorin_order
     && __atomic_exchange_n(&downstream_await, 0, __ATOMIC_ACQ_REL))
  {
    gchar *hash = piece->dsc_in.channels == 4 && piece->dsc_in.datatype == TYPE_FLOAT ? buffer_hash(in, a) : NULL;
    g_mutex_lock(&downstream_lock);
    g_strlcpy(downstream_hash, hash ? hash : "", sizeof(downstream_hash));
    g_strlcpy(downstream_op, self->op, sizeof(downstream_op));
    downstream_width = a->width;
    downstream_height = a->height;
    if(hash && !strcmp(hash, colorin_hash)) downstream_equal++;
    else downstream_differ++;
    g_mutex_unlock(&downstream_lock);
    g_free(hash);
  }
  /* A failed colorin output is zero-filled; a module after colorin must never
   * receive it, from a run or from the pixelpipe cache. */
  const int port = port_of(self->dev, piece->pipe);
  if(port >= 0 && __atomic_load_n(&zero_watch, __ATOMIC_ACQUIRE) && self->iop_order > colorin_order
     && in && piece->dsc_in.channels == 4 && piece->dsc_in.datatype == TYPE_FLOAT && a->width > 0 && a->height > 0)
  {
    const float *value = in;
    const size_t count = (size_t)a->width * a->height * 4;
    size_t i = 0;
    while(i < count && value[i] == 0.0f) i++;
    __atomic_add_fetch(&downstream_inputs[port], 1, __ATOMIC_RELAXED);
    if(i == count) __atomic_add_fetch(&zero_inputs[port], 1, __ATOMIC_RELAXED);
  }
  if(original) original(self, piece, in, out, a, b);
}

gboolean g_module_symbol(GModule *module, const gchar *name, gpointer *address)
{
  static gboolean (*real_symbol)(GModule *, const gchar *, gpointer *);
  if(!real_symbol) real_symbol = dlsym(RTLD_NEXT, "g_module_symbol");
  if(!real_symbol) return FALSE;
  const gboolean found = real_symbol(module, name, address);
  const char *file = g_module_name(module);
  if(found && file && strstr(file, "libcolorin."))
  {
    if(!strcmp(name, "gui_init")) { original_gui = (gui_init_fn)*address; *address = (gpointer)wrapped_gui_init; }
    if(!strcmp(name, "commit_params")) { original_commit = (commit_fn)*address; *address = (gpointer)wrapped_commit; }
    if(!strcmp(name, "process")) { original_process = (process_fn)*address; *address = (gpointer)wrapped_process; }
  }
  else if(found && file && !strcmp(name, "process"))
  {
    gchar *dir = g_path_get_dirname(file);
    const gboolean iop = g_str_has_suffix(dir, "/darktable/plugins");
    g_free(dir);
    g_mutex_lock(&plugin_lock);
    if(iop && plugin_count < (int)G_N_ELEMENTS(plugins))
    {
      plugins[plugin_count].module = module;
      plugins[plugin_count].process = (process_fn)*address;
      __atomic_store_n(&plugin_count, plugin_count + 1, __ATOMIC_RELEASE);
      *address = (gpointer)wrapped_plugin_process;
    }
    g_mutex_unlock(&plugin_lock);
  }
  return found;
}
