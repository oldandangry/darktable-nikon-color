#include "nikon_scene.h"

#include "nikon_scene_data.h"

#include <float.h>
#include <math.h>
#include <stddef.h>
#include <string.h>

/* The generated per-group arrays follow enum nikon_scene_group. */
typedef char nikon_scene_group_count
    [sizeof(nikon_scene_l) / sizeof(nikon_scene_l[0]) == NIKON_SCENE_GROUPS
     && sizeof(nikon_scene_version9) / sizeof(nikon_scene_version9[0]) == NIKON_SCENE_GROUPS ? 1 : -1];

/* The highest blend level a group admits: the map reaches 6, and so do the
 * version-9 gate tables, but the Z5 group's gate table reaches 10. */
static int blend_limit(int group)
{
  return nikon_scene_version9[group] ? 6 : 10;
}

/* The selection is defined in 16- and 32-bit integers that wrap. These two
 * narrow a wider value to them. */
static int16_t i16(int64_t value)
{
  const uint16_t narrowed = (uint16_t)value;
  return narrowed < 32768 ? (int16_t)narrowed : (int16_t)((int)narrowed - 65536);
}

static int32_t i32(int64_t value)
{
  const uint32_t narrowed = (uint32_t)value;
  return narrowed <= INT32_MAX ? (int32_t)narrowed : (int32_t)((int64_t)narrowed - 4294967296LL);
}

/* The selection's rounded integer division, including its negative-half
 * adjustment. */
static int rd(int64_t numerator, int64_t denominator)
{
  const int32_t n = i32(numerator);
  const int32_t d = i32(denominator);
  if(d == 0) return 0;

  if((uint32_t)((int64_t)n + 0x40000000LL) <= 0x7fffffffU)
  {
    int32_t q = i32((int64_t)i32((int64_t)n + n) / d);
    q = i32((int64_t)q + (n < 0 ? -1 : 1));
    q = i32((int64_t)q - (q < 0 ? -1 : 0));
    return q >= 0 ? q / 2 : -(int)((-(int64_t)q + 1) / 2);
  }
  return i32((int64_t)n / d);
}

static int finite_positive(double value)
{
  return isfinite(value) && value > 0.0;
}

int nikon_scene_q9(const double wb[3], int key[2])
{
  double gains[3];
  int result[2];
  if(!wb || !key) return NIKON_SCENE_INVALID;
  memcpy(gains, wb, sizeof(gains));
  if(!finite_positive(gains[0]) || !finite_positive(gains[1]) || !finite_positive(gains[2]))
    return NIKON_SCENE_INVALID;

  const double red = 512.0 * gains[0] / gains[1];
  const double blue = 512.0 * gains[2] / gains[1];
  if(!isfinite(red) || !isfinite(blue)) return NIKON_SCENE_OVERFLOW;
  if(red < 1.0 || red >= 32768.0 || blue < 1.0 || blue >= 32768.0)
    return NIKON_SCENE_RANGE;

  /* The Q9 conversion truncates toward zero. */
  result[0] = (int)red;
  result[1] = (int)blue;
  memcpy(key, result, sizeof(result));
  return NIKON_SCENE_OK;
}

static int valid_body(const int16_t body[9])
{
  const int64_t determinant =
      (int64_t)body[0] * ((int64_t)body[4] * body[8] - (int64_t)body[5] * body[7])
      - (int64_t)body[1] * ((int64_t)body[3] * body[8] - (int64_t)body[5] * body[6])
      + (int64_t)body[2] * ((int64_t)body[3] * body[7] - (int64_t)body[4] * body[6]);
  return determinant != 0;
}

/* The gate-table row for a gate word. */
static int gate_row(int group, int gate)
{
  const int value = gate / 4;
  for(int i = 0; i < 80; i++)
  {
    const int left = nikon_scene_selector_gate[group][i][0];
    const int right = nikon_scene_selector_gate[group][i + 1][0];
    if((i == 0 && value <= left) || ((i == 0 || left < value) && value <= right)) return i;
  }
  return 80;
}

/* The blend level for a body matrix, white-balance key, WhiteBalance code and
 * gate word. The key is carried through the calibrated body matrix to a cell
 * of the shared 32x44 map; the gate table can raise that cell's level. */
static int select_blend(int group, const int16_t body_q14[9], int red_q9, int blue_q9,
                      int auxiliary, int gate, int *blend)
{
  int16_t matrix[3][3];
  int16_t vector[3];
  int16_t value[3];
  int i, j, k;

  if(auxiliary == 21)
  {
    *blend = 0;
    return NIKON_SCENE_OK;
  }

  /* The group's calibration matrix times the body matrix, in 16 bits. */
  for(i = 0; i < 3; i++)
    for(j = 0; j < 3; j++)
    {
      int64_t sum = 0;
      for(k = 0; k < 3; k++)
        sum += (int64_t)nikon_scene_selector_cal[group][i][k] * body_q14[3 * k + j];
      matrix[i][j] = i16(rd(sum, 16384));
    }

  vector[0] = i16(rd((int64_t)nikon_scene_selector_reference_q11[group][0] * 2048,
                     (int64_t)red_q9 * 4));
  vector[1] = 2048;
  vector[2] = i16(rd((int64_t)nikon_scene_selector_reference_q11[group][1] * 2048,
                     (int64_t)blue_q9 * 4));
  for(i = 0; i < 3; i++)
  {
    int64_t sum = 0;
    for(k = 0; k < 3; k++) sum += (int64_t)matrix[i][k] * vector[k];
    value[i] = i16(rd(sum, 16384));
  }
  if(value[0] == 0) return NIKON_SCENE_DENOMINATOR;

  const int16_t x = i16(rd((int64_t)value[1] * 6848, value[0]));
  const int16_t y = i16(rd((int64_t)value[2] * 6848, value[0]));
  int column = (i16((int)x - (int)y) + 6144) / 256;
  int row = (i16(-(int)x - (int)y) + 1024) / 128;
  if(column < 0) column = 0;
  if(column > 43) column = 43;
  if(row < 0) row = 0;
  if(row > 31) row = 31;
  int selected = nikon_scene_selector_map[row][column];
  if(auxiliary == 0 || (auxiliary >= 17 && auxiliary <= 20))
  {
    const int raised = nikon_scene_selector_gate[group][gate_row(group, gate)][1];
    if(raised > selected) selected = raised;
  }
  if(selected < 0 || selected > blend_limit(group)) return NIKON_SCENE_UNSUPPORTED;
  *blend = selected;
  return NIKON_SCENE_OK;
}

int nikon_scene_select(int group, const double applied_rgb[3], int wb_enabled, const double as_shot_rgb[3],
                       int as_shot_auxiliary, int as_shot_gate, nikon_scene_selection *out)
{
  nikon_scene_selection selection;
  int applied[2], recorded[2];
  const double unity[3] = { 1.0, 1.0, 1.0 };
  if((wb_enabled && !applied_rgb) || !as_shot_rgb || !out) return NIKON_SCENE_INVALID;
  if(group < 0 || group >= NIKON_SCENE_GROUPS) return NIKON_SCENE_INVALID;
  const double *effective = wb_enabled ? applied_rgb : unity;
  if(!isfinite(effective[0]) || !isfinite(effective[1]) || !isfinite(effective[2])) return NIKON_SCENE_INVALID;
  const int applied_status = nikon_scene_q9(effective, applied);
  const int recorded_status = nikon_scene_q9(as_shot_rgb, recorded);
  /* A version-9 group takes its key from the NEF whatever gains are applied. */
  const int version9 = nikon_scene_version9[group];
  const int as_shot = (wb_enabled || !version9) && !applied_status && !recorded_status
                      && applied[0] == recorded[0] && applied[1] == recorded[1];
  const int key_status = version9 ? recorded_status : applied_status;
  if(key_status) return key_status;
  memcpy(selection.key, version9 ? recorded : applied, sizeof(selection.key));
  selection.auxiliary = as_shot ? as_shot_auxiliary : NIKON_SCENE_MANUAL_AUXILIARY;
  selection.gate = as_shot ? as_shot_gate : 0;
  memcpy(out, &selection, sizeof(selection));
  return NIKON_SCENE_OK;
}

/* Half away from zero, for a positive divisor. */
static int32_t round_away(int32_t value, int32_t divisor)
{
  const int32_t magnitude = value < 0 ? -value : value;
  const int32_t rounded = (magnitude + divisor / 2) / divisor;
  return value < 0 ? -rounded : rounded;
}

int nikon_scene_version9_kernel(int group, int blend, int *weight_q11, int16_t kernel_q8[32][6])
{
  int16_t kernel[32][6];
  if(!weight_q11 || !kernel_q8) return NIKON_SCENE_INVALID;
  if(group < 0 || group >= NIKON_SCENE_GROUPS) return NIKON_SCENE_INVALID;
  if(!nikon_scene_version9[group] || blend < 0 || blend > blend_limit(group)) return NIKON_SCENE_UNSUPPORTED;

  const int32_t weight = (10 - blend) * 2048 / 10;
  for(int i = 0; i < 32; i++)
    for(int j = 0; j < 6; j++)
    {
      const int32_t second = round_away(nikon_scene_u_six[group][i][j], 8);
      /* One truncation toward zero, then the clamp. */
      int32_t value = (nikon_scene_b_six[group][i][j] * weight + second * (2048 - weight)) / 2048;
      if(value < -512) value = -512;
      if(value > 511) value = 511;
      kernel[i][j] = (int16_t)value;
    }
  *weight_q11 = weight;
  memcpy(kernel_q8, kernel, sizeof(kernel));
  return NIKON_SCENE_OK;
}

int nikon_scene_prepare(int group, const int16_t body_q14[9], const int key[2], int auxiliary,
                        int gate, nikon_scene_state *out)
{
  nikon_scene_state prepared;
  int16_t version9_kernel[32][6];
  int i, j, k, blend;
  if(!body_q14 || !key || !out) return NIKON_SCENE_INVALID;
  if(group < 0 || group >= NIKON_SCENE_GROUPS) return NIKON_SCENE_INVALID;

  const int red_q9 = key[0];
  const int blue_q9 = key[1];
  if(red_q9 < 1 || red_q9 > 32767 || blue_q9 < 1 || blue_q9 > 32767)
    return NIKON_SCENE_RANGE;
  if(!valid_body(body_q14)) return NIKON_SCENE_INVALID;
  const int status = select_blend(group, body_q14, red_q9, blue_q9, auxiliary, gate, &blend);
  if(status) return status;
  const int version9 = nikon_scene_version9[group];
  if(version9)
  {
    int weight_q11;
    const int kernel_status = nikon_scene_version9_kernel(group, blend, &weight_q11, version9_kernel);
    if(kernel_status) return kernel_status;
  }

  memset(&prepared, 0, sizeof(prepared));
  prepared.q9[0] = red_q9;
  prepared.q9[1] = blue_q9;
  prepared.blend = blend;
  prepared.auxiliary = auxiliary;
  prepared.gate = gate;
  memcpy(prepared.opponent, nikon_scene_l[group], sizeof(prepared.opponent));
  double body[3][3];
  for(i = 0; i < 3; i++)
    for(j = 0; j < 3; j++)
      body[i][j] = (double)body_q14[3 * i + j] / 16384.0;
  /* P1 after the body matrix. */
  for(i = 0; i < 3; i++)
    for(j = 0; j < 3; j++)
      prepared.input[i][j] = ((double)nikon_scene_cms_p1_q10[i][0] / 1024.0 * body[0][j]
                              + (double)nikon_scene_cms_p1_q10[i][1] / 1024.0 * body[1][j])
                             + (double)nikon_scene_cms_p1_q10[i][2] / 1024.0 * body[2][j];
  memcpy(prepared.output, nikon_scene_output_r_adobe, sizeof(prepared.output));

  const int weight = nikon_scene_blend_weights_q8[blend];
  const double mix_b = (double)weight / 256.0;
  const double mix_u = (double)(256 - weight) / 256.0;
  const double terminal_neutral = nikon_scene_neutral_encoded / 39.0;
  if(!isfinite(terminal_neutral) || terminal_neutral <= 0.0)
    return NIKON_SCENE_INVALID;

  for(i = 0; i < 32; i++)
  {
    double coefficients[6];
    double k_matrix[3][3];
    for(j = 0; j < 6; j++)
      coefficients[j] = version9 ? (double)version9_kernel[i][j] / 256.0
                              : mix_b * ((double)nikon_scene_b_six[group][i][j] / 256.0)
                                  + mix_u * ((double)nikon_scene_u_six[group][i][j] / 2048.0);

    /* Every kernel has the exact neutral column (1, 0, 0). */
    k_matrix[0][0] = 1.0;
    k_matrix[0][1] = coefficients[4];
    k_matrix[0][2] = coefficients[5];
    k_matrix[1][0] = 0.0;
    k_matrix[1][1] = coefficients[0];
    k_matrix[1][2] = coefficients[1];
    k_matrix[2][0] = 0.0;
    k_matrix[2][1] = coefficients[2];
    k_matrix[2][2] = coefficients[3];

    for(j = 0; j < 3; j++)
      for(k = 0; k < 2; k++)
      {
        const int column_index = k + 1;
        const double first = nikon_scene_terminal[j][0] * k_matrix[0][column_index]
                           + nikon_scene_terminal[j][1] * k_matrix[1][column_index];
        const double product = first
                             + nikon_scene_terminal[j][2] * k_matrix[2][column_index];
        prepared.sectors[i][j][k] = product / terminal_neutral;
        if(!isfinite(prepared.sectors[i][j][k])) return NIKON_SCENE_OVERFLOW;
      }
  }

  memcpy(out, &prepared, sizeof(prepared));
  return NIKON_SCENE_OK;
}

static double signed_power(double value, double power)
{
  return copysign(pow(fabs(value), power), value);
}

int nikon_scene_apply(const nikon_scene_state *state, const double in[3],
                      double out[3])
{
  double input[3];
  double cms_rgb[3];
  double opponent[3];
  double terminal_rgb[3];
  double result[3];
  double radius = 0.0;
  int i;
  if(!state || !in || !out || state->blend < 0 || state->blend > 10
     || state->q9[0] < 1 || state->q9[0] > 32767
     || state->q9[1] < 1 || state->q9[1] > 32767)
    return NIKON_SCENE_INVALID;
  memcpy(input, in, sizeof(input));
  for(i = 0; i < 3; i++)
  {
    if(!isfinite(input[i])) return NIKON_SCENE_INVALID;
    cms_rgb[i] = (state->input[i][0] * input[0] + state->input[i][1] * input[1])
                + state->input[i][2] * input[2];
    if(!isfinite(cms_rgb[i])) return NIKON_SCENE_OVERFLOW;
    if(fabs(cms_rgb[i]) > radius) radius = fabs(cms_rgb[i]);
  }
  if(radius == 0.0)
  {
    result[0] = result[1] = result[2] = 0.0;
    memcpy(out, result, sizeof(result));
    return NIKON_SCENE_OK;
  }

  /* Encode the three channels once, then apply L in the defined order. */
  double power_rgb[3];
  for(i = 0; i < 3; i++)
    power_rgb[i] = signed_power(cms_rgb[i] / radius, nikon_scene_inverse_gamma);
  for(i = 0; i < 3; i++)
    opponent[i] = (state->opponent[i][0] * power_rgb[0]
                 + state->opponent[i][1] * power_rgb[1])
                 + state->opponent[i][2] * power_rgb[2];

  const double a = fabs(opponent[1]);
  const double b = fabs(opponent[2]);
  const double denominator = a + b;
  double ratio = denominator != 0.0 ? 8.0 * b / denominator : 0.0;
  if(ratio > 8.0) ratio = 8.0;
  int segment = (int)ratio;
  if(segment > 7) segment = 7;
  const double t = ratio - segment;
  const int quadrant = opponent[2] > 0.0 ? 2 + (opponent[1] >= 0.0)
                       : (opponent[1] > 0.0 ? 1 : 0);
  const int pair_index = quadrant * 8 + segment;
  const int lo = nikon_scene_hue_pairs[pair_index][0];
  const int hi = nikon_scene_hue_pairs[pair_index][1];
  if(lo >= 32 || hi >= 32) return NIKON_SCENE_INVALID;

  for(i = 0; i < 3; i++)
  {
    double f_cb = (1.0 - t) * state->sectors[lo][i][0]
                + t * state->sectors[hi][i][0];
    double f_cr = (1.0 - t) * state->sectors[lo][i][1]
                + t * state->sectors[hi][i][1];
    const double linear = (opponent[0] + f_cb * opponent[1]) + f_cr * opponent[2];
    terminal_rgb[i] = radius * signed_power(linear, nikon_scene_gamma);
    if(!isfinite(terminal_rgb[i])) return NIKON_SCENE_OVERFLOW;
  }
  for(i = 0; i < 3; i++)
  {
    result[i] = (state->output[i][0] * terminal_rgb[0]
               + state->output[i][1] * terminal_rgb[1])
               + state->output[i][2] * terminal_rgb[2];
    if(!isfinite(result[i])) return NIKON_SCENE_OVERFLOW;
  }
  memcpy(out, result, sizeof(result));
  return NIKON_SCENE_OK;
}

int nikon_scene_pixel(const nikon_scene_state *state, const float in[4],
                      float out[4])
{
  float input_pixel[4];
  double input[3];
  double transformed[3];
  float result[4];
  int status;
  if(!out) return NIKON_SCENE_INVALID;
  if(in) memcpy(input_pixel, in, sizeof(input_pixel));
  memset(out, 0, 4 * sizeof(*out));
  if(!state || !in) return NIKON_SCENE_INVALID;
  memcpy(&out[3], &input_pixel[3], sizeof(input_pixel[3]));

  input[0] = (double)input_pixel[0];
  input[1] = (double)input_pixel[1];
  input[2] = (double)input_pixel[2];
  status = nikon_scene_apply(state, input, transformed);
  if(status != NIKON_SCENE_OK) return status;
  for(int i = 0; i < 3; i++)
  {
    if(!isfinite(transformed[i]) || fabs(transformed[i]) > FLT_MAX)
      return NIKON_SCENE_OVERFLOW;
    result[i] = (float)transformed[i];
    if(!isfinite(result[i])) return NIKON_SCENE_OVERFLOW;
  }
  memcpy(&result[3], &input_pixel[3], sizeof(result[3]));
  memcpy(out, result, sizeof(result));
  return NIKON_SCENE_OK;
}
