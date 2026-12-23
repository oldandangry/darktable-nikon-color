/* Injected only into the disposable native Windows GUI test process. */
#include "develop/develop.h"
#include "develop/imageop.h"
#include "develop/blend.h"
#include "develop/pixelpipe_hb.h"
#include "common/image.h"
#include "common/undo.h"
#include "common/chromatic_adaptation.h"
#include "common/illuminants.h"
#include "control/control.h"
#include "control/conf.h"
#include "control/jobs/control_jobs.h"
#include "imageio/imageio_module.h"
#include <glib/gstdio.h>
#include <windows.h>
#include <tlhelp32.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int stage, ticks, stable, calls;
static gboolean stock_mode;
static goffset last_export_size;
static wchar_t events_path[MAX_PATH];
static volatile LONG faults;

/* One JSON line per event, written with Win32 calls only so the exception
   recorder can use it. Repeat runs read these to place an exit fault. */
static void event_line(const char *text, int length)
{
  if(!events_path[0] || length <= 0) return;
  HANDLE file = CreateFileW(events_path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                            OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
  if(file == INVALID_HANDLE_VALUE) return;
  DWORD written = 0;
  WriteFile(file, text, (DWORD)length, &written, NULL);
  CloseHandle(file);
}
static void event_marker(const char *name)
{
  char line[160];
  const int n = _snprintf(line, sizeof(line), "{\"event\":\"%s\",\"tick_ms\":%llu,\"thread\":%lu}\n",
                          name, (unsigned long long)GetTickCount64(), GetCurrentThreadId());
  if(n > 0 && n < (int)sizeof(line)) event_line(line, n);
}
/* The modules loaded when the actor quits, with their ranges, so a fault in a
   module unloaded during shutdown can still be named. */
static void module_marker(void)
{
  HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, 0);
  if(snapshot == INVALID_HANDLE_VALUE) return;
  GString *line = g_string_new("{\"event\":\"modules\",\"list\":[");
  MODULEENTRY32W entry; entry.dwSize = sizeof(entry);
  gboolean first = TRUE;
  if(Module32FirstW(snapshot, &entry))
    do
    {
      gchar *name = g_utf16_to_utf8((const gunichar2 *)entry.szModule, -1, NULL, NULL, NULL);
      g_string_append_printf(line, "%s[\"%s\",\"0x%llx\",\"0x%lx\"]", first ? "" : ",", name ? name : "?",
                             (unsigned long long)(ULONG_PTR)entry.modBaseAddr, entry.modBaseSize);
      g_free(name); first = FALSE;
    }
    while(Module32NextW(snapshot, &entry));
  CloseHandle(snapshot);
  g_string_append(line, "]}\n");
  event_line(line->str, (int)line->len);
  g_string_free(line, TRUE);
}
static int frame_text(char *out, size_t room, DWORD64 address)
{
  HMODULE module = NULL; wchar_t wide[MAX_PATH]; char name[MAX_PATH] = "?";
  DWORD64 base = 0;
  if(GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                        (LPCWSTR)(ULONG_PTR)address, &module) && GetModuleFileNameW(module, wide, MAX_PATH))
  {
    const wchar_t *leaf = wcsrchr(wide, L'\\');
    WideCharToMultiByte(CP_UTF8, 0, leaf ? leaf + 1 : wide, -1, name, sizeof(name), NULL, NULL);
    base = (DWORD64)(ULONG_PTR)module;
  }
  return _snprintf(out, room, "[\"%s\",\"0x%llx\"]", name, (unsigned long long)(address - base));
}
/* First-chance record of a fatal-class exception on any thread: code, faulting
   module and offset, and an x64 unwind of that thread's stack. It changes no
   handling: the search continues to darktable's and GraphicsMagick's handlers. */
static LONG WINAPI record_fault(EXCEPTION_POINTERS *info)
{
  const DWORD code = info->ExceptionRecord->ExceptionCode;
  if(code != EXCEPTION_ACCESS_VIOLATION && code != EXCEPTION_ILLEGAL_INSTRUCTION
     && code != EXCEPTION_PRIV_INSTRUCTION && code != EXCEPTION_INT_DIVIDE_BY_ZERO
     && code != EXCEPTION_IN_PAGE_ERROR && code != 0xC0000374)
    return EXCEPTION_CONTINUE_SEARCH;
  if(InterlockedIncrement(&faults) > 16) return EXCEPTION_CONTINUE_SEARCH;
  char line[8192];
  const NT_TIB *tib = (const NT_TIB *)NtCurrentTeb();
  const DWORD64 low = (DWORD64)(ULONG_PTR)tib->StackLimit, high = (DWORD64)(ULONG_PTR)tib->StackBase;
  const ULONG_PTR *detail = info->ExceptionRecord->ExceptionInformation;
  int n = _snprintf(line, sizeof(line),
                    "{\"event\":\"fault\",\"tick_ms\":%llu,\"thread\":%lu,\"code\":\"0x%08lX\",\"access\":%llu,"
                    "\"target\":\"0x%llx\",\"frames\":[",
                    (unsigned long long)GetTickCount64(), GetCurrentThreadId(), code,
                    (unsigned long long)(info->ExceptionRecord->NumberParameters > 0 ? detail[0] : 0),
                    (unsigned long long)(info->ExceptionRecord->NumberParameters > 1 ? detail[1] : 0));
  CONTEXT context = *info->ContextRecord;
  for(int i = 0; i < 40 && context.Rip && n > 0 && n < (int)sizeof(line) - 400; i++)
  {
    n += _snprintf(line + n, sizeof(line) - n, "%s", i ? "," : "");
    n += frame_text(line + n, sizeof(line) - n, context.Rip);
    DWORD64 image = 0;
    PRUNTIME_FUNCTION function = RtlLookupFunctionEntry(context.Rip, &image, NULL);
    if(function)
    {
      PVOID handler_data = NULL; DWORD64 frame = 0;
      RtlVirtualUnwind(UNW_FLAG_NHANDLER, image, context.Rip, function, &context, &handler_data, &frame, NULL);
    }
    else if(context.Rsp >= low && context.Rsp + 8 <= high)
    {
      context.Rip = *(const DWORD64 *)(ULONG_PTR)context.Rsp; context.Rsp += 8;
    }
    else break;
    if(context.Rsp < low || context.Rsp >= high) break;
  }
  if(n > 0 && n < (int)sizeof(line) - 4) { n += _snprintf(line + n, sizeof(line) - n, "]}\n"); event_line(line, n); }
  return EXCEPTION_CONTINUE_SEARCH;
}
static float expected_red, saved_green;
typedef struct snapshot_t { dt_iop_module_t *m; void *bytes; int size; gboolean enabled; } snapshot_t;
static snapshot_t before[16], after[16];
static int before_count, after_count;
static dt_iop_module_t *stock_cat;
static void *stock_bytes;

static dt_iop_module_t *find_module(dt_develop_t *dev, const char *name)
{
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(!strcmp(m->op, name)) return m;
  }
  return NULL;
}
/* darktable 5.6.1 to 5.8.0 run luarc on a Lua thread after the GUI starts; the
   bundled script_manager there calls darktable.gui.current_view(), which
   dereferences a NULL view once shutdown has cleared it. The checks pass a
   --luacmd that runs after luarc and stores this session's result path in a
   Lua preference; quitting only after it appears keeps the test off that
   upstream race. */
static int lua_waits;
static gboolean lua_ready(void)
{
  const char *want = g_getenv("NIKON_WINDOWS_GUI_RESULT");
  const char *have = dt_conf_get_string_const("lua/nikon_actor/lua_ready");
  return want && have && !strcmp(want, have);
}
static gboolean await_lua(gpointer unused)
{
  (void)unused;
  const gboolean ready = lua_ready();
  if(!ready && ++lua_waits < 240) return G_SOURCE_CONTINUE;
  event_marker(ready ? "lua_ready" : "lua_wait_timeout");
  module_marker();
  event_marker("quit");
  dt_control_quit();
  return G_SOURCE_REMOVE;
}
static void finish(const char *status, const char *message)
{
  dt_develop_t *dev = darktable.develop;
  dt_iop_module_t *colorin = dev ? find_module(dev, "colorin") : NULL;
  dt_iop_module_t *wb = dev ? find_module(dev, "temperature") : NULL;
  gchar *ch = colorin && colorin->params ? g_compute_checksum_for_data(G_CHECKSUM_SHA256, colorin->params, colorin->params_size) : NULL;
  gchar *wh = wb && wb->params ? g_compute_checksum_for_data(G_CHECKSUM_SHA256, wb->params, wb->params_size) : NULL;
  const char *path = g_getenv("NIKON_WINDOWS_GUI_RESULT");
  FILE *f = path ? g_fopen(path, "w") : NULL;
  if(f)
  {
    fprintf(f, "{\"status\":\"%s\",\"message\":\"%s\",\"stage\":%d,\"colorin_params_sha256\":\"%s\",\"wb_params_sha256\":\"%s\",\"wb_enabled\":%s}\n",
            status, message, stage, ch ? ch : "", wh ? wh : "", wb && wb->enabled ? "true" : "false");
    fclose(f);
  }
  g_free(ch); g_free(wh);
  if(g_getenv("NIKON_WINDOWS_GUI_AWAIT_LUA"))
  {
    g_timeout_add(250, await_lua, NULL);
    return;
  }
  module_marker();
  event_marker("quit");
  dt_control_quit();
}
static int snapshot(dt_develop_t *dev, snapshot_t *snap)
{
  int n = 0;
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(strcmp(m->op,"colorin") && strcmp(m->op,"temperature") && strcmp(m->op,"channelmixerrgb")) continue;
    if(n >= 16 || !m->params || m->params_size <= 0) return -1;
    snap[n].m = m; snap[n].size = m->params_size; snap[n].enabled = m->enabled;
    snap[n].bytes = malloc(m->params_size);
    if(!snap[n].bytes) return -1;
    memcpy(snap[n].bytes, m->params, m->params_size); n++;
  }
  return n;
}
static gboolean same(snapshot_t *snap, int n)
{
  for(int i = 0; i < n; i++)
    if(snap[i].m->enabled != snap[i].enabled || snap[i].m->params_size != snap[i].size
       || memcmp(snap[i].m->params, snap[i].bytes, snap[i].size)) return FALSE;
  return TRUE;
}
static GtkWidget *find_toggle(GtkWidget *widget)
{
  if(GTK_IS_CHECK_BUTTON(widget))
  {
    const char *label = gtk_button_get_label(GTK_BUTTON(widget));
    if(label && !strcmp(label,"Nikon scene-linear color")) return widget;
  }
  if(GTK_IS_CONTAINER(widget))
  {
    GList *children = gtk_container_get_children(GTK_CONTAINER(widget)); GtkWidget *found = NULL;
    for(GList *l = children; l && !found; l = g_list_next(l)) found = find_toggle(l->data);
    g_list_free(children); return found;
  }
  return NULL;
}
/* A screen pipe publishes its picture as a frame since 5.8.0; backbuf stays NULL. */
static gboolean preview_shown(dt_develop_t *dev)
{
  return dev->preview_pipe->frame && dev->preview_pipe->output_imgid == dev->image_storage.id;
}
static gboolean preview_wb(dt_develop_t *dev, float *red)
{
  for(GList *l = dev->preview_pipe->nodes; l; l = g_list_next(l))
  {
    dt_dev_pixelpipe_iop_t *piece = l->data;
    if(piece && piece->module && !strcmp(piece->module->op,"colorin"))
    { *red = piece->dsc_in.temperature.coeffs[0]; return piece->dsc_in.temperature.enabled; }
  }
  return FALSE;
}
static gboolean start_export(dt_develop_t *dev)
{
  const char *path = g_getenv("NIKON_WINDOWS_GUI_EXPORT");
  dt_imageio_module_format_t *format = dt_imageio_get_format_by_name("tiff");
  dt_imageio_module_storage_t *storage = dt_imageio_get_storage_by_name("disk");
  if(!path || !format || !storage) return FALSE;
  dt_dev_write_history(dev);
  gchar *template_path = g_strdup(path);
  for(gchar *c = template_path; *c; c++) if(*c == '\\') *c = '/';
  dt_conf_set_string("plugins/imageio/storage/disk/file_directory", template_path);
  g_free(template_path);
  dt_conf_set_int("plugins/imageio/storage/disk/overwrite", 0);
  GList *images = g_list_append(NULL, GINT_TO_POINTER(dev->image_storage.id));
  char no_style[] = "";
  stage = 8; ticks = 0; stable = 0;
  gchar *metadata = dt_lib_export_metadata_get_conf();
  dt_control_export(images,256,256,dt_imageio_get_index_of_format(format),
                    dt_imageio_get_index_of_storage(storage),FALSE,FALSE,FALSE,FALSE,1.0,
                    FALSE,no_style,FALSE,DT_COLORSPACE_NONE,"",DT_INTENT_PERCEPTUAL,0,metadata);
  g_free(metadata);
  return TRUE;
}
static gboolean export_settled(void)
{
  const char *path = g_getenv("NIKON_WINDOWS_GUI_EXPORT");
  gchar *filename = g_strconcat(path,".tif",NULL);
  GStatBuf info;
  const gboolean exists = g_stat(filename,&info) == 0 && info.st_size > 0;
  g_free(filename);
  if(exists && info.st_size == last_export_size) stable++; else stable = 0;
  if(exists) last_export_size = info.st_size;
  return stable >= 8;
}
static gboolean offline_mode;
static gboolean take_original_away(const dt_imgid_t id)
{
  gchar path[PATH_MAX] = { 0 };
  dt_image_full_path(id, path, sizeof(path), NULL);
  if(dt_image_local_copy_set(id)) return FALSE;
  gchar *moved = g_strconcat(path, ".offline", NULL);
  const gboolean gone = g_rename(path, moved) == 0 && !g_file_test(path, G_FILE_TEST_EXISTS);
  g_free(moved);
  return gone;
}
/* Version-9 scenario (NIKON_WINDOWS_GUI_SCENARIO=version9), the sequence of
   gui_actor.c's. On a version-9 NEF and a pair that admits it: a one-pixel
   probe without a commit through colorin's real process callback (as shot,
   changed, disabled, restored, then non-finite and keyless enabled
   coefficients), then on the
   live full and preview pipes as shot -> changed -> restored -> disabled ->
   enabled, each rendering both pipes, with no zero-filled input after colorin.
   Before returning to an earlier state the actor flushes both idle pipes'
   caches. For each state it records each pipe's latest colorin call after the
   edit (WB descriptor and 16 input and output samples), which the driver
   compares with the independent reference on that call's own input. Windows has no symbol
   interposition, so before activation the actor swaps colorin's commit_params
   and process_plain, and every other module's process_plain, on each instance
   and on its shared module data. The pipes call process_plain through the
   module's default process, so a swapped pointer sees every CPU run; the
   session runs with OpenCL disabled so that every module runs on the CPU. */
typedef void (*commit_fn)(dt_iop_module_t *, dt_iop_params_t *, dt_dev_pixelpipe_t *, dt_dev_pixelpipe_iop_t *);
typedef void (*process_fn)(dt_iop_module_t *, dt_dev_pixelpipe_iop_t *, const void *const, void *const,
                           const dt_iop_roi_t *const, const dt_iop_roi_t *const);
enum { PORT_FULL, PORT_PREVIEW, PORT_COUNT };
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
typedef struct plugin_process_t { dt_iop_module_so_t *so; process_fn process; } plugin_process_t;
static plugin_process_t plugins[256];
static int plugin_count, colorin_order;
static commit_fn original_commit;
static process_fn original_process;
static gboolean version9_mode;
static GMutex version9_lock;
static int preview_commits, preview_calls, stable_commits = -1, stable_calls = -1, stable_ticks;
static int port_calls[PORT_COUNT], port_commits[PORT_COUNT], release_calls[PORT_COUNT], release_commits[PORT_COUNT];
static int zero_watch, zero_inputs[PORT_COUNT], downstream_inputs[PORT_COUNT];
static version9_live_t version9_latest[PORT_COUNT];
static int version9_nikon[PORT_COUNT], version9_probe_request, version9_probe_result, version9_probe_commits[2];
static float version9_probe_out[VERSION9_PROBES][4];
static int version9_probe_shutdown[VERSION9_PROBES];
static float version9_red;
static int version9_preset;
static const char *version9_failed = "";

static int port_of(const dt_develop_t *dev, const dt_dev_pixelpipe_t *pipe)
{
  if(!dev || !pipe) return -1;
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
/* Count from here: later colorin calls and commits are reruns and recommits. */
static void mark_release(void)
{
  for(int k = 0; k < PORT_COUNT; k++)
  {
    release_calls[k] = __atomic_load_n(&port_calls[k], __ATOMIC_ACQUIRE);
    release_commits[k] = __atomic_load_n(&port_commits[k], __ATOMIC_ACQUIRE);
  }
}
static int reruns(const int port)
{
  return __atomic_load_n(&port_calls[port], __ATOMIC_ACQUIRE) - release_calls[port];
}
static gboolean version9_stable(void)
{
  const int commits = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
  const int runs = __atomic_load_n(&preview_calls, __ATOMIC_RELAXED);
  if(commits != stable_commits || runs != stable_calls)
  {
    stable_commits = commits; stable_calls = runs; stable_ticks = 0;
  }
  return ++stable_ticks >= 8;
}
static void wrapped_commit(dt_iop_module_t *self, dt_iop_params_t *p, dt_dev_pixelpipe_t *pipe,
                           dt_dev_pixelpipe_iop_t *piece)
{
  const int port = port_of(self->dev, pipe);
  if(port >= 0) __atomic_add_fetch(&port_commits[port], 1, __ATOMIC_ACQ_REL);
  if(port == PORT_PREVIEW) __atomic_add_fetch(&preview_commits, 1, __ATOMIC_RELAXED);
  if(port >= 0)
  {
    const gboolean *nikon = self->so->get_p(p, "nikon_scene");
    __atomic_store_n(&version9_nikon[port], nikon && *nikon, __ATOMIC_RELEASE);
  }
  original_commit(self, p, pipe, piece);
}
/* One pixel through the real preview piece and its prepared state, without a
   commit. The changed and disabled white balance prepare the shared state again
   for the manual context; the restored as-shot white balance prepares it back.
   A shadow pipe would take a terminal error so the real pipe runs on, and a
   shadow module without GUI data sets no trouble message. It runs once, so its
   copies are static rather than on a worker thread's stack. */
static void version9_probe(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece, const dt_iop_roi_t *a)
{
  static dt_iop_module_t shadow_module;
  static dt_dev_pixelpipe_t shadow_pipe;
  static dt_dev_pixelpipe_iop_t shadow;
  static float pixel[4] __attribute__((aligned(64)));
  static float result[VERSION9_PROBES][4] __attribute__((aligned(64)));
  version9_probe_commits[0] = __atomic_load_n(&preview_commits, __ATOMIC_RELAXED);
  shadow_module = *self;
  shadow_module.gui_data = NULL;
  shadow_pipe = *piece->pipe;
  shadow = *piece;
  shadow.pipe = &shadow_pipe;
  shadow.module = &shadow_module;
  pixel[0] = 0.3f; pixel[1] = 0.2f; pixel[2] = 0.1f; pixel[3] = 0.625f;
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
static void wrapped_process(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece, const void *const in,
                            void *const out, const dt_iop_roi_t *const a, const dt_iop_roi_t *const b)
{
  const int port = port_of(self->dev, piece->pipe);
  original_process(self, piece, in, out, a, b);
  if(port >= 0 && version9_mode && __atomic_load_n(&version9_nikon[port], __ATOMIC_ACQUIRE)
     && !pipe_stopped(piece->pipe))
  {
    version9_live_t captured;
    version9_sample_live(&captured, piece, __atomic_load_n(&port_calls[port], __ATOMIC_RELAXED) + 1, in, out, a);
    g_mutex_lock(&version9_lock);
    version9_latest[port] = captured;
    g_mutex_unlock(&version9_lock);
    if(port == PORT_PREVIEW && __atomic_exchange_n(&version9_probe_request, 0, __ATOMIC_ACQ_REL))
      version9_probe(self, piece, a);
  }
  if(port == PORT_PREVIEW) __atomic_add_fetch(&preview_calls, 1, __ATOMIC_RELAXED);
  if(port >= 0) __atomic_add_fetch(&port_calls[port], 1, __ATOMIC_ACQ_REL);
}
/* A failed colorin output is zero-filled; a module after colorin must never
   receive it, from a run or from the pixelpipe cache. */
static void wrapped_plugin_process(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece, const void *const in,
                                   void *const out, const dt_iop_roi_t *const a, const dt_iop_roi_t *const b)
{
  process_fn original = NULL;
  const int n = __atomic_load_n(&plugin_count, __ATOMIC_ACQUIRE);
  for(int i = 0; i < n && !original; i++)
    if(plugins[i].so == self->so) original = plugins[i].process;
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
/* Swap the pointers on every instance and its module data. Each module's
   original process is kept once, by module data, as a later instance copies it. */
static gboolean version9_install(dt_develop_t *dev)
{
  for(GList *l = dev->iop; l; l = g_list_next(l))
  {
    dt_iop_module_t *m = l->data;
    if(!strcmp(m->op, "colorin"))
    {
      if(m->process_plain == wrapped_process) continue;
      if(!original_process) { original_process = m->process_plain; original_commit = m->commit_params; }
      if(!original_process || !original_commit || m->process_plain != original_process
         || m->commit_params != original_commit) return FALSE;
      m->so->commit_params = wrapped_commit;
      m->so->process_plain = wrapped_process;
      __atomic_store_n(&m->commit_params, wrapped_commit, __ATOMIC_RELEASE);
      __atomic_store_n(&m->process_plain, wrapped_process, __ATOMIC_RELEASE);
      continue;
    }
    if(!m->process_plain || m->process_plain == wrapped_plugin_process) continue;
    process_fn original = NULL;
    for(int i = 0; i < plugin_count && !original; i++)
      if(plugins[i].so == m->so) original = plugins[i].process;
    if(!original)
    {
      if(plugin_count >= (int)G_N_ELEMENTS(plugins)) return FALSE;
      original = m->process_plain;
      plugins[plugin_count].so = m->so;
      plugins[plugin_count].process = original;
      __atomic_store_n(&plugin_count, plugin_count + 1, __ATOMIC_RELEASE);
    }
    if(m->process_plain != original) return FALSE;
    m->so->process_plain = wrapped_plugin_process;
    __atomic_store_n(&m->process_plain, wrapped_plugin_process, __ATOMIC_RELEASE);
  }
  return original_process != NULL;
}
static void version9_report(void)
{
  const char *path = g_getenv("NIKON_WINDOWS_GUI_RESULT");
  gchar *name = path ? g_strconcat(path, ".version9.json", NULL) : NULL;
  FILE *f = name ? g_fopen(name, "w") : NULL;
  g_free(name);
  if(!f) return;
  fprintf(f, "{\"ports\":[\"full\",\"preview\"],\"status_codes\":{\"VALID\":%d,\"ERROR\":%d},"
          "\"stop_error\":%d,\"failed_step\":\"%s\",\"wrapped_modules\":%d,\"steps\":[",
          DT_DEV_PIXELPIPE_VALID, DT_DEV_PIXELPIPE_ERROR, DT_DEV_PIXELPIPE_STOP_ERROR, version9_failed,
          __atomic_load_n(&plugin_count, __ATOMIC_ACQUIRE));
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
          __atomic_load_n(&version9_probe_result, __ATOMIC_ACQUIRE), version9_probe_commits[0],
          version9_probe_commits[1]);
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
static gboolean version9_finish(const char *status, const char *message)
{
  version9_report();
  finish(status, message);
  return FALSE;
}
/* Save only samples captured after this step's edit. */
static gboolean version9_judge(const dt_develop_t *dev, const int index)
{
  version9_step_t *s = &version9_steps[index];
  s->passed = TRUE;
  g_mutex_lock(&version9_lock);
  for(int k = 0; k < PORT_COUNT; k++)
  {
    s->reruns[k] = reruns(k);
    s->recommits[k] = __atomic_load_n(&port_commits[k], __ATOMIC_ACQUIRE) - release_commits[k];
    s->status[k] = port_status(dev, k);
    s->live[k] = version9_latest[k];
    s->passed &= s->live[k].call > release_calls[k];
  }
  g_mutex_unlock(&version9_lock);
  return s->passed;
}
static gboolean version9_fail(const int index, const char *reason)
{
  version9_steps[index].passed = FALSE;
  version9_failed = version9_steps[index].label;
  return version9_finish("FAIL", reason);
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
static gboolean version9_tick(dt_develop_t *dev, GtkWidget *button, gboolean *nikon, dt_iop_module_t *colorin,
                              dt_iop_module_t *wb, float *red, float *green, int *preset)
{
  if(!dev->full.pipe) return TRUE;
  if(stage == 0)
  {
    if(port_status(dev, PORT_PREVIEW) != DT_DEV_PIXELPIPE_VALID || *nikon) return TRUE;
    if(!version9_install(dev))
      return version9_fail(VERSION9_AS_SHOT, "the process and commit wrappers could not be installed");
    if(offline_mode && !take_original_away(dev->image_storage.id))
      return version9_fail(VERSION9_AS_SHOT, "could not leave only darktable's local copy");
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
     || !version9_stable() || !version9_judge(dev, index))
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
    return version9_finish("PASS", "version-9 live WB samples and no-commit probe captured");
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

/* NIKON_WINDOWS_GUI_OFFLINE: the photo's original is offline. In the first
   session darktable makes its own local copy of the opened photo, and the
   original is renamed before Nikon is switched on. The reload session starts
   with the original gone, so it cannot name the photo on the command line: it
   goes from the lighttable to the darkroom, which opens the catalog's only
   photo. The version-9 sequence has no reload session. */
static void open_from_lighttable(void)
{
  static gboolean opened;
  const dt_view_t *view = darktable.view_manager ? dt_view_manager_get_current_view(darktable.view_manager) : NULL;
  if(opened || ticks < 8 || !view || strcmp(view->module_name, "lighttable")) return;
  opened = TRUE;
  dt_ctl_switch_mode_to("darkroom");
}

static gboolean stock_tick(dt_develop_t *dev);
static gboolean tick(gpointer unused)
{
  (void)unused;
  if(++ticks > 600)
  {
    if(version9_mode) version9_report();
    finish("FAIL","actor timed out");
    return G_SOURCE_REMOVE;
  }
  if(offline_mode && g_getenv("NIKON_WINDOWS_GUI_RELOAD")) open_from_lighttable();
  dt_develop_t *dev = darktable.develop;
  if(!dev || !dev->gui_attached || !dt_is_valid_imgid(dev->image_storage.id) || !dev->preview_pipe) return G_SOURCE_CONTINUE;
  if(stock_mode) return stock_tick(dev);
  dt_iop_module_t *ci = find_module(dev,"colorin"), *wb = find_module(dev,"temperature");
  if(!ci || !ci->widget || !ci->params || !wb || !wb->params) return G_SOURCE_CONTINUE;
  GtkWidget *button = find_toggle(ci->widget);
  gboolean *on = ci->so->get_p(ci->params,"nikon_scene");
  float *red = wb->so->get_p(wb->params,"red"), *green = wb->so->get_p(wb->params,"green");
  int *preset = wb->so->get_p(wb->params,"preset");
  if(!button || !on || !red || !green || !preset) return G_SOURCE_CONTINUE;
  const int status = dev->preview_pipe->status;
  if(ticks % 8 == 1)
  {
    const char *trace = g_getenv("NIKON_WINDOWS_GUI_TRACE");
    FILE *log = trace ? g_fopen(trace,"a") : NULL;
    if(log)
    {
      fprintf(log,"{\"stage\":%d,\"tick\":%d,\"preview_status\":%d,\"preview_runs\":%llu,\"nikon\":%s,\"red\":%.9g,\"green\":%.9g}\n",
              stage,ticks,status,(unsigned long long)dev->preview_pipe->runs,*on ? "true" : "false",*red,*green);
      fclose(log);
    }
  }
  if(version9_mode)
    return version9_tick(dev, button, on, ci, wb, red, green, preset) ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  if(stage == 0 && status == DT_DEV_PIXELPIPE_VALID)
  {
    if(g_getenv("NIKON_WINDOWS_GUI_RELOAD"))
    {
      if(!*on || !wb->enabled || !preview_shown(dev)) { finish("FAIL","reload not active or rendered"); return G_SOURCE_REMOVE; }
      finish("PASS","saved Nikon history reloaded and rendered"); return G_SOURCE_REMOVE;
    }
    if(*on) { finish("FAIL","Nikon active before test"); return G_SOURCE_REMOVE; }
    int cats = 0;
    for(GList *l = dev->iop; l; l = g_list_next(l))
    {
      dt_iop_module_t *m = l->data;
      if(!strcmp(m->op,"channelmixerrgb") && m->enabled) { stock_cat = m; cats++; }
    }
    /* the auto-applied instance stores no parameters: blending off, all bytes at defaults */
    if(cats != 1 || !stock_cat->default_params || memcmp(stock_cat->params,stock_cat->default_params,stock_cat->params_size)
       || (stock_cat->blend_params && stock_cat->blend_params->mask_mode != DEVELOP_MASK_DISABLED))
    { finish("FAIL","expected one auto-applied color calibration instance at its defaults"); return G_SOURCE_REMOVE; }
    stock_bytes = malloc(stock_cat->params_size);
    if(!stock_bytes) { finish("FAIL","allocation failed"); return G_SOURCE_REMOVE; }
    memcpy(stock_bytes,stock_cat->params,stock_cat->params_size);
    before_count = snapshot(dev,before);
    if(before_count < 3) { finish("FAIL","snapshot failed"); return G_SOURCE_REMOVE; }
    if(offline_mode && !take_original_away(dev->image_storage.id))
    { finish("FAIL","could not leave only darktable's local copy"); return G_SOURCE_REMOVE; }
    stage = 1; ticks = 0; gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button),TRUE);
  }
  else if(stage == 1 && status == DT_DEV_PIXELPIPE_VALID && *on)
  {
    if(!activation_settings(ci, wb, red, green, preset))
    { finish("FAIL","activation settings incorrect"); return G_SOURCE_REMOVE; }
    /* contract v2: the pure-CAT instance is disabled with its parameters unchanged */
    if(stock_cat->enabled || memcmp(stock_cat->params,stock_bytes,stock_cat->params_size))
    { finish("FAIL","auto-applied color calibration not disabled unchanged"); return G_SOURCE_REMOVE; }
    after_count = snapshot(dev,after); stage = 2; ticks = 0; dt_undo_do_undo(darktable.undo,DT_UNDO_HISTORY);
  }
  else if(stage == 2 && status == DT_DEV_PIXELPIPE_VALID && !*on)
  {
    if(!same(before,before_count)) { finish("FAIL","undo did not restore state"); return G_SOURCE_REMOVE; }
    stage = 3; ticks = 0; dt_undo_do_redo(darktable.undo,DT_UNDO_HISTORY);
  }
  else if(stage == 3 && status == DT_DEV_PIXELPIPE_VALID && *on)
  {
    if(after_count < 3 || !same(after,after_count)) { finish("FAIL","redo did not restore state"); return G_SOURCE_REMOVE; }
    if(++stable < 8) return G_SOURCE_CONTINUE;
    calls = dev->preview_pipe->runs; *red *= 1.1f; expected_red = *red; *preset = 2;
    stage = 4; ticks = 0; dt_dev_add_history_item(dev,wb,TRUE); dt_iop_gui_update(wb);
  }
  else if(stage == 4 && status == DT_DEV_PIXELPIPE_VALID && dev->preview_pipe->runs > calls)
  {
    float observed = 0.f;
    if(!preview_wb(dev,&observed) || fabsf(observed-expected_red) > 1e-6f)
    { finish("FAIL","WB descriptor not refreshed"); return G_SOURCE_REMOVE; }
    saved_green = *green; *green = 0.f; *preset = 2; stage = 5; ticks = 0;
    dt_dev_add_history_item(dev,wb,TRUE); dt_iop_gui_update(wb);
  }
  else if(stage == 5 && status == DT_DEV_PIXELPIPE_ERROR)
  {
    calls = dev->preview_pipe->runs; if(dev->full.widget) gtk_widget_queue_draw(dev->full.widget);
    stage = 6; ticks = 0;
  }
  else if(stage == 6 && status == DT_DEV_PIXELPIPE_ERROR && ticks >= 12)
  {
    if(dev->preview_pipe->runs != calls) { finish("FAIL","error redraw retried"); return G_SOURCE_REMOVE; }
    *green = saved_green; *preset = 2; stage = 7; ticks = 0;
    dt_dev_add_history_item(dev,wb,TRUE); dt_iop_gui_update(wb);
  }
  else if(stage == 7 && status == DT_DEV_PIXELPIPE_VALID && dev->preview_pipe->runs > calls)
  {
    if(!start_export(dev)) { finish("FAIL","export setup unavailable"); return G_SOURCE_REMOVE; }
  }
  else if(stage == 8 && export_settled())
  { finish("PASS","activation disables pure CAT, undo redo WB descriptor error recovery GUI-process export"); return G_SOURCE_REMOVE; }
  return G_SOURCE_CONTINUE;
}
/* Stock host (no Nikon path): the same GTK session shape without the Nikon
   stages, so exit behaviour can be compared. One WB edit, export, quit; the
   reload session only waits for a rendered preview. */
static gboolean stock_tick(dt_develop_t *dev)
{
  dt_iop_module_t *wb = find_module(dev,"temperature");
  if(!wb || !wb->params) return G_SOURCE_CONTINUE;
  float *red = wb->so->get_p(wb->params,"red");
  int *preset = wb->so->get_p(wb->params,"preset");
  if(!red || !preset) return G_SOURCE_CONTINUE;
  const int status = dev->preview_pipe->status;
  if(stage == 0 && status == DT_DEV_PIXELPIPE_VALID)
  {
    if(g_getenv("NIKON_WINDOWS_GUI_RELOAD"))
    {
      if(!wb->enabled || !preview_shown(dev)) { finish("FAIL","reload not rendered"); return G_SOURCE_REMOVE; }
      finish("PASS","stock saved history reloaded and rendered"); return G_SOURCE_REMOVE;
    }
    calls = dev->preview_pipe->runs; *red *= 1.1f; *preset = 2;
    stage = 7; ticks = 0; dt_dev_add_history_item(dev,wb,TRUE); dt_iop_gui_update(wb);
  }
  else if(stage == 7 && status == DT_DEV_PIXELPIPE_VALID && dev->preview_pipe->runs > calls)
  {
    if(!start_export(dev)) { finish("FAIL","export setup unavailable"); return G_SOURCE_REMOVE; }
  }
  else if(stage == 8 && export_settled())
  { finish("PASS","stock WB edit and GUI-process export"); return G_SOURCE_REMOVE; }
  return G_SOURCE_CONTINUE;
}
static DWORD WINAPI start_actor(LPVOID arg)
{
  (void)arg;
  stock_mode = g_getenv("NIKON_WINDOWS_GUI_STOCK") != NULL;
  offline_mode = g_getenv("NIKON_WINDOWS_GUI_OFFLINE") != NULL;
  const char *scenario = g_getenv("NIKON_WINDOWS_GUI_SCENARIO");
  version9_mode = scenario && !strcmp(scenario, "version9");
  g_timeout_add(250,tick,NULL);
  return 0;
}
BOOL WINAPI DllMain(HINSTANCE dll, DWORD reason, LPVOID reserved)
{
  (void)reserved;
  if(reason == DLL_PROCESS_DETACH && reserved) event_marker("process_detach");
  if(reason == DLL_PROCESS_ATTACH)
  {
    DisableThreadLibraryCalls(dll);
    const DWORD length = GetEnvironmentVariableW(L"NIKON_WINDOWS_GUI_EVENTS", events_path, MAX_PATH);
    if(length == 0 || length >= MAX_PATH) events_path[0] = L'\0';
    else AddVectoredExceptionHandler(1, record_fault);
    event_marker("attach");
    HANDLE thread = CreateThread(NULL,0,start_actor,NULL,0,NULL);
    if(thread) CloseHandle(thread);
  }
  return TRUE;
}
