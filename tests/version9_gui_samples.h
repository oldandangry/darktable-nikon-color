/* Shared by the disposable Linux and Windows GUI actors. */
#ifndef VERSION9_GUI_SAMPLES_H
#define VERSION9_GUI_SAMPLES_H

#include "develop/pixelpipe_cache.h"

/* A running pipe's stop word is PROCESSING; any later value is a stop. */
static gboolean pipe_stopped(dt_dev_pixelpipe_t *pipe)
{
  return dt_atomic_get_int(&pipe->shutdown) > DT_DEV_PIXELPIPE_PROCESSING;
}

enum { VERSION9_SAMPLE_GRID = 4, VERSION9_SAMPLES = VERSION9_SAMPLE_GRID * VERSION9_SAMPLE_GRID };

typedef struct version9_live_t
{
  int call;
  gboolean wb_enabled, alpha_equal;
  float wb_rgb[3], input[VERSION9_SAMPLES][4], output[VERSION9_SAMPLES][4];
} version9_live_t;

/* Capture the buffers of the original callback. The observer never processes
 * the live piece again or borrows either buffer after the callback returns. */
static void version9_sample_live(version9_live_t *capture, const dt_dev_pixelpipe_iop_t *piece, const int call,
                                 const float *in, const float *out, const dt_iop_roi_t *roi)
{
  capture->call = call;
  capture->wb_enabled = piece->dsc_in.temperature.enabled;
  capture->alpha_equal = TRUE;
  for(int c = 0; c < 3; c++)
    capture->wb_rgb[c] = capture->wb_enabled ? piece->dsc_in.temperature.coeffs[c] : 1.0f;
  for(size_t y = 0; y < VERSION9_SAMPLE_GRID; y++)
    for(size_t x = 0; x < VERSION9_SAMPLE_GRID; x++)
    {
      const size_t row = (2 * y + 1) * roi->height / (2 * VERSION9_SAMPLE_GRID);
      const size_t col = (2 * x + 1) * roi->width / (2 * VERSION9_SAMPLE_GRID);
      const size_t offset = 4 * (row * roi->width + col);
      const size_t sample = y * VERSION9_SAMPLE_GRID + x;
      memcpy(capture->input[sample], in + offset, sizeof(capture->input[sample]));
      memcpy(capture->output[sample], out + offset, sizeof(capture->output[sample]));
      capture->alpha_equal &= !memcmp(in + offset + 3, out + offset + 3, sizeof(float));
    }
}

static void version9_write_values(FILE *f, const float *values, const int count)
{
  fputc('[', f);
  for(int c = 0; c < count; c++)
  {
    if(c) fputc(',', f);
    if(isfinite(values[c])) fprintf(f, "%.9g", values[c]);
    else fputs("null", f);
  }
  fputc(']', f);
}

static void version9_write_live(FILE *f, const version9_live_t *capture)
{
  fprintf(f, "{\"call\":%d,\"wb_enabled\":%s,\"alpha_equal\":%s,\"wb_rgb\":", capture->call,
          capture->wb_enabled ? "true" : "false", capture->alpha_equal ? "true" : "false");
  version9_write_values(f, capture->wb_rgb, 3);
  fputs(",\"samples\":[", f);
  for(int k = 0; k < VERSION9_SAMPLES; k++)
  {
    fputs(k ? ",{\"input\":" : "{\"input\":", f);
    version9_write_values(f, capture->input[k], 4);
    fputs(",\"output\":", f);
    version9_write_values(f, capture->output[k], 4);
    fputc('}', f);
  }
  fputs("]}", f);
}

/* Flush completed pipes before restoring a WB state which could hit the
 * pixelpipe cache. Do not block GTK on a worker or race its cache flags. */
static gboolean version9_flush_caches(dt_develop_t *dev)
{
  dt_dev_pixelpipe_t *full = dev->full.pipe, *preview = dev->preview_pipe;
  if(dt_pthread_mutex_trylock(&full->mutex)) return FALSE;
  const gboolean locked = !dt_pthread_mutex_trylock(&preview->mutex);
  if(locked)
  {
    dt_dev_pixelpipe_cache_flush(full);
    dt_dev_pixelpipe_cache_flush(preview);
    dt_pthread_mutex_unlock(&preview->mutex);
  }
  dt_pthread_mutex_unlock(&full->mutex);
  return locked;
}

static gboolean version9_check_wb_edges(process_fn run_process, dt_iop_module_t *module, dt_dev_pixelpipe_iop_t *shadow,
                                        const float pixel[4], const float manual[4], const dt_iop_roi_t *roi)
{
  const float invalid[] = { NAN, INFINITY, -INFINITY };
  const dt_iop_buffer_dsc_t descriptor = shadow->dsc_in;
  const float zero[4] = { 0.0f };
  gboolean pass = TRUE;
  for(int k = 0; k < (int)G_N_ELEMENTS(invalid); k++)
  {
    float out[4] __attribute__((aligned(64))) = { 1.0f, 1.0f, 1.0f, 1.0f };
    shadow->dsc_in = descriptor;
    shadow->dsc_in.temperature.coeffs[k] = invalid[k];
    dt_atomic_set_int(&shadow->pipe->shutdown, DT_DEV_PIXELPIPE_PROCESSING);
    run_process(module, shadow, pixel, out, roi, roi);
    pass &= dt_atomic_get_int(&shadow->pipe->shutdown) == DT_DEV_PIXELPIPE_STOP_ERROR
            && !memcmp(out, zero, sizeof(out));
  }
  float out[4] __attribute__((aligned(64)));
  shadow->dsc_in = descriptor;
  shadow->dsc_in.temperature.coeffs[0] = 0.0f;
  dt_atomic_set_int(&shadow->pipe->shutdown, DT_DEV_PIXELPIPE_PROCESSING);
  run_process(module, shadow, pixel, out, roi, roi);
  pass &= !pipe_stopped(shadow->pipe)
          && !memcmp(out, manual, sizeof(out));
  /* The shadow shares the real piece's prepared state. Restore it. */
  shadow->dsc_in = descriptor;
  dt_atomic_set_int(&shadow->pipe->shutdown, DT_DEV_PIXELPIPE_PROCESSING);
  run_process(module, shadow, pixel, out, roi, roi);
  return pass && !pipe_stopped(shadow->pipe);
}

#endif
