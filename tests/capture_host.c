/* External Linux-only LD_PRELOAD observation/fault injector for host tests.
 * Intercepts only the real colorin process entry resolved by darktable's loader.
 * Not installed or linked into the product. */
#define _GNU_SOURCE
#include "develop/imageop.h"
#include "develop/develop.h"
#include "common/iop_profile.h"
#include "develop/pixelpipe_hb.h"
#include "develop/tiling.h"
#include "offline_photo.h"
#include <gmodule.h>
#include <glib/gstdio.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static gboolean (*resolve_symbol)(GModule *, const gchar *, gpointer *);
typedef void (*process_fn)(dt_iop_module_t *, dt_dev_pixelpipe_iop_t *,
                           const void *, void *, const dt_iop_roi_t *, const dt_iop_roi_t *);
static process_fn original;
typedef void (*commit_fn)(dt_iop_module_t *, dt_iop_params_t *, dt_dev_pixelpipe_t *, dt_dev_pixelpipe_iop_t *);
static commit_fn original_commit;
static void *stock_params;
/* The nikon_scene and output_rgb values of the last colorin commit, -1 when
   the field is absent. */
static int committed_nikon = -1;
static int committed_output_rgb = -1;
/* A running pipe holds PROCESSING; any later word is a stop. */
static gboolean pipe_stopped(dt_dev_pixelpipe_t *pipe)
{
  return dt_atomic_get_int(&pipe->shutdown) > DT_DEV_PIXELPIPE_PROCESSING;
}
static size_t stock_params_size;
static void compare_stock(dt_iop_module_t *module, dt_dev_pixelpipe_iop_t *piece,
                          const void *input, const void *output,
                          const dt_iop_roi_t *roi_in, const dt_iop_roi_t *roi_out,
                          size_t bytes, const char *dir)
{
  const char *library_path = getenv("NIKON_HOST_ORIGINAL_COLORIN");
  if(!library_path || !stock_params || !stock_params_size) return;
  void *library = dlopen(library_path, RTLD_NOW | RTLD_LOCAL);
  if(!library) { fprintf(stderr, "[stock compare] dlopen: %s\n", dlerror()); return; }
  typedef void (*pipe_fn)(dt_iop_module_t *, dt_dev_pixelpipe_t *, dt_dev_pixelpipe_iop_t *);
  pipe_fn old_init = (pipe_fn)dlsym(library, "init_pipe");
  pipe_fn old_cleanup = (pipe_fn)dlsym(library, "cleanup_pipe");
  commit_fn old_commit = (commit_fn)dlsym(library, "commit_params");
  process_fn process_old = (process_fn)dlsym(library, "process");
  int (*old_version)(void) = (int (*)(void))dlsym(library, "dt_module_mod_version");
  if(!old_init || !old_cleanup || !old_commit || !process_old || !old_version || old_version() != 8)
  { fprintf(stderr, "[stock compare] incompatible original module\n"); dlclose(library); return; }
  dt_develop_t shadow_dev = *module->dev;
  shadow_dev.allprofile_info = NULL;
  dt_iop_module_t shadow_module = *module;
  shadow_module.dev = &shadow_dev;
  dt_dev_pixelpipe_t shadow_pipe = *piece->pipe;
  shadow_pipe.work_profile_info = NULL;
  shadow_pipe.input_profile_info = NULL;
  dt_dev_pixelpipe_iop_t shadow_piece = *piece;
  shadow_piece.pipe = &shadow_pipe;
  shadow_piece.module = &shadow_module;
  shadow_piece.data = NULL;
  dt_atomic_set_int(&shadow_pipe.shutdown, DT_DEV_PIXELPIPE_PROCESSING);
  old_init(&shadow_module, &shadow_pipe, &shadow_piece);
  old_commit(&shadow_module, stock_params, &shadow_pipe, &shadow_piece);
  float *old_output = NULL;
  if(posix_memalign((void **)&old_output, 64, bytes) == 0)
  {
    process_old(&shadow_module, &shadow_piece, input, old_output, roi_in, roi_out);
    size_t mismatches = 0;
    for(size_t i = 0; i < bytes / sizeof(float); i++)
    {
      uint32_t a, b;
      memcpy(&a, (const char *)output + i*sizeof(float), sizeof(a));
      memcpy(&b, old_output+i, sizeof(b));
      mismatches += a != b;
    }
    char path[4096]; snprintf(path, sizeof(path), "%s/stock_original_output.f32", dir);
    FILE *dump = g_fopen(path, "wb");
    if(dump) { fwrite(old_output, 1, bytes, dump); fclose(dump); }
    snprintf(path, sizeof(path), "%s/stock_off_comparison.json", dir);
    FILE *f = g_fopen(path, "w");
    if(f)
    {
      fprintf(f, "{\"components\":%zu,\"bit_disagreements\":%zu,\"original_version\":8,"
                 "\"v8_params_bytes\":%zu,\"output_rgb\":%d,\"output_cst\":%d,\"stopped\":%s}\n",
              bytes / sizeof(float), mismatches, stock_params_size, committed_output_rgb, piece->dsc_out.cst,
              pipe_stopped(&shadow_pipe) ? "true" : "false");
      fclose(f);
    }
    free(old_output);
  }
  old_cleanup(&shadow_module, &shadow_pipe, &shadow_piece);
  while(shadow_dev.allprofile_info)
  {
    dt_ioppr_cleanup_profile_info(shadow_dev.allprofile_info->data);
    dt_free_align(shadow_dev.allprofile_info->data);
    shadow_dev.allprofile_info = g_list_delete_link(shadow_dev.allprofile_info, shadow_dev.allprofile_info);
  }
  dlclose(library);
}
static double elapsed(const struct timespec *start, const struct timespec *end)
{
  return (end->tv_sec - start->tv_sec) + (end->tv_nsec - start->tv_nsec) * 1e-9;
}
static void capture_commit(dt_iop_module_t *module, dt_iop_params_t *params,
                           dt_dev_pixelpipe_t *pipe, dt_dev_pixelpipe_iop_t *piece)
{
  const char *dir = getenv("NIKON_HOST_CAPTURE_DIR");
  const gboolean *nikon = module->so->get_p(params, "nikon_scene");
  const gboolean *output_rgb = module->so->get_p(params, "output_rgb");
  committed_output_rgb = output_rgb ? (*output_rgb ? 1 : 0) : -1;
  committed_nikon = nikon ? (*nikon ? 1 : 0) : -1;
  struct timespec start, end;
  clock_gettime(CLOCK_MONOTONIC, &start);
  original_commit(module, params, pipe, piece);
  if(getenv("NIKON_HOST_ORIGINAL_COLORIN") && nikon && !*nikon)
  {
    const size_t size = (const char *)nikon - (const char *)params;
    if(size > 0 && size < 65536)
    {
      void *copy = malloc(size);
      if(copy) { memcpy(copy, params, size); free(stock_params); stock_params = copy; stock_params_size = size; }
    }
  }
  clock_gettime(CLOCK_MONOTONIC, &end);
  if(dir && getenv("NIKON_HOST_BENCHMARK") && nikon && *nikon)
  {
    char path[4096]; snprintf(path, sizeof(path), "%s/commit_times.jsonl", dir);
    FILE *f = g_fopen(path, "a");
    if(f) { fprintf(f, "{\"seconds\":%.12g}\n", elapsed(&start, &end)); fclose(f); }
  }
}
static void benchmark_process(dt_iop_module_t *module, dt_dev_pixelpipe_iop_t *piece,
                              const void *input, const void *output,
                              const dt_iop_roi_t *roi_in, const dt_iop_roi_t *roi_out,
                              size_t bytes, const char *dir)
{
  float *scratch = NULL;
  if(posix_memalign((void **)&scratch, 64, bytes) != 0) return;
  struct timespec start, end;
  const dt_iop_buffer_dsc_t saved = piece->dsc_in;
  float pixel[4] __attribute__((aligned(64))) = {0.8f, 0.15f, 0.4f, 1.f};
  float wb_output[4] __attribute__((aligned(64)));
  dt_iop_roi_t one = *roi_in; one.width = one.height = 1;
  piece->dsc_in.temperature.enabled = TRUE;
  piece->dsc_in.temperature.coeffs[0] = 878.f / 512.f;
  piece->dsc_in.temperature.coeffs[1] = 1.f;
  piece->dsc_in.temperature.coeffs[2] = 890.f / 512.f;
  clock_gettime(CLOCK_MONOTONIC, &start);
  original(module, piece, pixel, wb_output, &one, &one);
  clock_gettime(CLOCK_MONOTONIC, &end);
  const double wb_seconds = elapsed(&start, &end);
  piece->dsc_in = saved;
  original(module, piece, pixel, wb_output, &one, &one); /* restore real key */
  original(module, piece, input, scratch, roi_in, roi_out); /* warm */
  double seconds[5];
  for(int i = 0; i < 5; i++)
  {
    clock_gettime(CLOCK_MONOTONIC, &start);
    original(module, piece, input, scratch, roi_in, roi_out);
    clock_gettime(CLOCK_MONOTONIC, &end);
    seconds[i] = elapsed(&start, &end);
  }
  const gboolean equal = !memcmp(output, scratch, bytes);
  char path[4096]; snprintf(path, sizeof(path), "%s/benchmark.json", dir);
  FILE *f = g_fopen(path, "w");
  if(f)
  {
    const double mp = (double)roi_in->width * roi_in->height / 1e6;
    fprintf(f, "{\"pixels\":%zu,\"warmup_calls\":1,\"seconds\":[%.12g,%.12g,%.12g,%.12g,%.12g],"
               "\"mpixels_per_second\":[%.12g,%.12g,%.12g,%.12g,%.12g],"
               "\"synthetic_one_pixel_changed_wb_seconds\":%.12g,\"last_matches_initial_bits\":%s,\"stopped\":%s}\n",
            (size_t)roi_in->width * roi_in->height, seconds[0],seconds[1],seconds[2],seconds[3],seconds[4],
            mp/seconds[0],mp/seconds[1],mp/seconds[2],mp/seconds[3],mp/seconds[4],wb_seconds,
            equal ? "true" : "false", pipe_stopped(piece->pipe) ? "true" : "false");
    fclose(f);
  }
  free(scratch);
}
static unsigned call_number;

static void capture_process(dt_iop_module_t *module, dt_dev_pixelpipe_iop_t *piece,
                            const void *input, void *output,
                            const dt_iop_roi_t *roi_in, const dt_iop_roi_t *roi_out)
{
  const unsigned call = __atomic_fetch_add(&call_number, 1, __ATOMIC_RELAXED);
  const char *dir = getenv("NIKON_HOST_CAPTURE_DIR");
  const char *inject = getenv("NIKON_HOST_INJECT_CALL");
  const gboolean sane = input && output && roi_in && roi_out && roi_in->width > 0 && roi_in->height > 0
    && roi_out->width == roi_in->width && roi_out->height == roi_in->height
    && (size_t)roi_in->width <= SIZE_MAX / (size_t)roi_in->height / (4 * sizeof(float));
  const size_t bytes = sane ? (size_t)roi_in->width * roi_in->height * 4 * sizeof(float) : 0;
  void *modified = NULL;
  /* Test-only replay: a call whose input has the saved buffer's size gets that
   * buffer instead, so two builds can be compared on identical input. */
  const char *replay = getenv("NIKON_HOST_REPLAY_INPUT");
  gboolean replayed = FALSE;
  if(sane && replay)
  {
    FILE *f = g_fopen(replay, "rb");
    if(f && !fseek(f, 0, SEEK_END) && ftell(f) == (long)bytes && !fseek(f, 0, SEEK_SET)
       && !posix_memalign(&modified, 64, bytes))
    {
      replayed = fread(modified, 1, bytes, f) == bytes;
      if(replayed) input = modified;
      else { free(modified); modified = NULL; }
    }
    if(f) fclose(f);
  }
  if(sane && !replayed && inject && strtoul(inject, NULL, 10) == call)
  {
    if(posix_memalign(&modified, 64, bytes) != 0) modified = NULL;
    if(modified)
    {
      memcpy(modified, input, bytes);
      const uint32_t nanbits = 0x7fc00000u;
      memcpy((char *)modified + (bytes / 16 / 2) * 16, &nanbits, sizeof(nanbits));
      input = modified;
    }
  }
  const dt_iop_order_iccprofile_info_t *input_profile = dt_ioppr_get_pipe_input_profile_info(piece->pipe);
  const dt_iop_order_iccprofile_info_t *work_profile = dt_ioppr_get_pipe_work_profile_info(piece->pipe);
  char path[4096];
  if(dir && sane)
  {
    snprintf(path, sizeof(path), "%s/call_%06u_input.f32", dir, call);
    FILE *f = g_fopen(path, "wb");
    if(f) { fwrite(input, 1, bytes, f); fclose(f); }
  }
  original(module, piece, input, output, roi_in, roi_out);
  if(dir && sane && !modified && call == 0 && getenv("NIKON_HOST_ORIGINAL_COLORIN"))
    compare_stock(module, piece, input, output, roi_in, roi_out, bytes, dir);
  if(dir && sane && !modified && call == 0 && getenv("NIKON_HOST_BENCHMARK")
     && !pipe_stopped(piece->pipe))
    benchmark_process(module, piece, input, output, roi_in, roi_out, bytes, dir);
  if(dir && sane)
  {
    snprintf(path, sizeof(path), "%s/call_%06u_output.f32", dir, call);
    FILE *f = g_fopen(path, "wb");
    if(f) { fwrite(output, 1, bytes, f); fclose(f); }
    snprintf(path, sizeof(path), "%s/call_%06u.json", dir, call);
    f = g_fopen(path, "w");
    if(f)
    {
      fprintf(f, "{\"call\":%u,\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d,"
              "\"scale\":%.9g,\"tiled\":%s,\"wb_enabled\":%s,\"wb\":[%.9g,%.9g,%.9g],"
              "\"input_cst\":%d,\"live_cst\":%d,\"output_cst\":%d,\"input_profile\":%d,\"work_profile\":%d,\"stopped\":%s,"
              "\"terminal_error\":%s,\"injected\":%s,\"replayed\":%s,\"nikon_scene\":%d,\"output_rgb\":%d}\n",
              call, roi_in->x, roi_in->y, roi_in->width, roi_in->height, roi_in->scale,
              piece->pipe->tiling ? "true" : "false", piece->dsc_in.temperature.enabled ? "true" : "false",
              piece->dsc_in.temperature.coeffs[0], piece->dsc_in.temperature.coeffs[1],
              piece->dsc_in.temperature.coeffs[2], piece->dsc_in.cst, piece->pipe->dsc.cst, piece->dsc_out.cst,
              input_profile ? input_profile->type : -1, work_profile ? work_profile->type : -1,
              pipe_stopped(piece->pipe) ? "true" : "false",
              dt_atomic_get_int(&piece->pipe->shutdown) == DT_DEV_PIXELPIPE_STOP_ERROR ? "true" : "false",
              modified && !replayed ? "true" : "false", replayed ? "true" : "false", committed_nikon,
              committed_output_rgb);
      fclose(f);
    }
  }
  free(modified);
}

gboolean g_module_symbol(GModule *module, const gchar *name, gpointer *address)
{
  if(!resolve_symbol) resolve_symbol = dlsym(RTLD_NEXT, "g_module_symbol");
  if(!resolve_symbol) return FALSE;
  const gboolean found = resolve_symbol(module, name, address);
  const char *file = g_module_name(module);
  if(found && file && strstr(file, "libcolorin.") && !strcmp(name, "process"))
  {
    original = (process_fn)*address;
    *address = (gpointer)capture_process;
  }
  else if(found && file && strstr(file, "libcolorin.") && !strcmp(name, "commit_params"))
  {
    original_commit = (commit_fn)*address;
    *address = (gpointer)capture_commit;
  }
  return found;
}

/* Test-only override: force the stock tiler to exercise tile paths. The real
 * pointwise operation needs no third image; never install this override. */
void default_tiling_callback(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece,
                             const dt_iop_roi_t *roi_in, const dt_iop_roi_t *roi_out,
                             dt_develop_tiling_t *tiling)
{
  typedef void (*tiling_fn)(dt_iop_module_t *, dt_dev_pixelpipe_iop_t *,
                            const dt_iop_roi_t *, const dt_iop_roi_t *, dt_develop_tiling_t *);
  static tiling_fn real_callback;
  if(!real_callback) real_callback = (tiling_fn)dlsym(RTLD_NEXT, "default_tiling_callback");
  if(!real_callback) abort();
  real_callback(self, piece, roi_in, roi_out, tiling);
  if(getenv("NIKON_HOST_FORCE_TILES") && self && !strcmp(self->op, "colorin"))
    tiling->factor = 3.0f;
}

/* Compare stock-tiler output with the same real module on the exact same outer
 * input. The aligned reference is test-only scratch and is never published. */
void default_process_tiling(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece,
                            const void *input, void *output, const dt_iop_roi_t *roi_in,
                            const dt_iop_roi_t *roi_out, const int bpp)
{
  typedef void (*tiling_process_fn)(dt_iop_module_t *, dt_dev_pixelpipe_iop_t *,
                                    const void *, void *, const dt_iop_roi_t *, const dt_iop_roi_t *, int);
  static tiling_process_fn real_tiler;
  if(!real_tiler) real_tiler = (tiling_process_fn)dlsym(RTLD_NEXT, "default_process_tiling");
  if(!real_tiler) abort();
  real_tiler(self, piece, input, output, roi_in, roi_out, bpp);
  const char *dir = getenv("NIKON_HOST_CAPTURE_DIR");
  if(!getenv("NIKON_HOST_SAME_INPUT") || !dir || !self || strcmp(self->op, "colorin")
     || pipe_stopped(piece->pipe) || !original
     || !input || !output || bpp != 16 || roi_in->width <= 0 || roi_in->height <= 0
     || roi_in->width != roi_out->width || roi_in->height != roi_out->height
     || (size_t)roi_out->width > SIZE_MAX / (size_t)roi_out->height / 16) return;
  const size_t count = (size_t)roi_out->width * roi_out->height * 4;
  float *reference = NULL;
  if(posix_memalign((void **)&reference, 64, count * sizeof(float)) != 0) return;
  original(self, piece, input, reference, roi_in, roi_out);
  size_t different = 0;
  for(size_t i = 0; i < count; i++)
  {
    uint32_t a, b;
    memcpy(&a, (const char *)output + i * sizeof(float), sizeof(a));
    memcpy(&b, reference + i, sizeof(b));
    different += a != b;
  }
  char path[4096];
  snprintf(path, sizeof(path), "%s/same_input_comparison.json", dir);
  FILE *f = g_fopen(path, "w");
  if(f)
  {
    fprintf(f, "{\"components\":%zu,\"bit_disagreements\":%zu,\"stopped\":%s}\n",
            count, different, pipe_stopped(piece->pipe) ? "true" : "false");
    fclose(f);
  }
  free(reference);
}
