#ifndef NIKON_SCENE_H
#define NIKON_SCENE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Colour groups: EXIF models that share one set of colour data. The order is
 * that of the generated data. Groups Z7 to Z5 are the version-8 models
 * (Expeed 6), groups Z8 to Z50II the version-9 ones (Expeed 7); the two
 * versions blend their hue coefficients by different rules. */
enum nikon_scene_group
{
  NIKON_SCENE_Z7 = 0,    /* NIKON Z 7, NIKON Z 7_2 */
  NIKON_SCENE_Z6 = 1,    /* NIKON Z 6, NIKON Z 6_2, NIKON D780 */
  NIKON_SCENE_Z50 = 2,   /* NIKON Z 50, NIKON Z fc, NIKON Z 30 */
  NIKON_SCENE_Z5 = 3,    /* NIKON Z 5 */
  NIKON_SCENE_Z8 = 4,    /* NIKON Z 8, NIKON Z 9 */
  NIKON_SCENE_Z6III = 5, /* NIKON Z6_3 */
  NIKON_SCENE_ZF = 6,    /* NIKON Z f, NIKON Z5_2, NIKON Z5_2C */
  NIKON_SCENE_Z50II = 7, /* NIKON Z50_2 */
  NIKON_SCENE_GROUPS = 8
};

typedef struct nikon_scene_state
{
  int q9[2];
  int blend;               /* the blend level selected from the inputs around it */
  int auxiliary;
  int gate;
  double input[3][3];    /* P1 * body: camera RGB to the operation's input */
  double opponent[3][3]; /* the group's L: power-encoded RGB to opponent coordinates */
  double output[3][3];   /* the operation's output to linear Rec.2020 */
  double sectors[32][3][2];
} nikon_scene_state;

enum nikon_scene_status
{
  NIKON_SCENE_OK = 0,
  NIKON_SCENE_INVALID = 1,
  NIKON_SCENE_RANGE = 2,
  NIKON_SCENE_DENOMINATOR = 3,
  NIKON_SCENE_UNSUPPORTED = 4,
  NIKON_SCENE_OVERFLOW = 5
};

/* The Q9 key of finite positive RGB white-balance gains: red and blue over
 * green times 512, truncated. */
int nikon_scene_q9(const double wb[3], int key[2]);

/* The WhiteBalance code that stands for a manually set white balance. */
enum
{
  NIKON_SCENE_MANUAL_AUXILIARY = 3
};

/* The inputs that select the blend level: the Q9 key, the WhiteBalance code
 * (auxiliary) and the gate word (nikon_nef.h). */
typedef struct nikon_scene_selection
{
  int key[2];
  int auxiliary;
  int gate;
} nikon_scene_selection;

/* Resolve the selector's inputs from the applied white balance and the NEF's
 * as-shot gains, WhiteBalance code and gate. A version-8 group keys on the
 * applied gains, or unity when disabled, and requires a Q9 key. A version-9
 * group always keys on the NEF's as-shot gains. A matching applied Q9 key
 * selects with the NEF's code and gate, except that disabled white balance on
 * a version-9 group always uses the manual context: code 3, with gate 0 since
 * that code does not read the gate. Finite keyless applied gains also take
 * that context on a version-9 group. Disabled white balance ignores
 * applied_rgb and accepts NULL. Non-finite enabled gains, missing required
 * pointers and unknown groups return INVALID. A missing required key returns
 * the Q9 conversion's status. Failure leaves out unchanged. */
int nikon_scene_select(int group, const double applied_rgb[3], int wb_enabled, const double as_shot_rgb[3],
                       int as_shot_auxiliary, int as_shot_gate, nikon_scene_selection *out);

/* Prepare an immutable transform for the image's colour group (an enum
 * nikon_scene_group value) and signed Q14 body matrix. key, auxiliary and
 * gate are the selector's inputs (nikon_scene_select), which the state
 * records. They select the blend level: 0 uses the group's first coefficient
 * bank B alone, 10 its second bank U alone. Code 0 or 17-20 raises the level
 * to the group's gate-table value; 21 selects level 0. The selector reads the
 * body matrix alone; the transform applies P1, linear sRGB to Adobe RGB in
 * Q10, after it, and reads the operation's output as Adobe RGB. A version-9
 * group admits levels 0-6 and takes its hue kernels from
 * nikon_scene_version9_kernel; a version-8 group admits levels 0-10. */
int nikon_scene_prepare(int group, const int16_t body_q14[9], const int key[2], int auxiliary,
                        int gate, nikon_scene_state *out);

/* A version-9 group's hue kernels at one blend level from 0 to 6: the Q11
 * weight w = trunc((10 - level) 2048 / 10) and, per sector and coefficient of
 * the group's B and U, the Q8 kernel
 * K = clamp(trunc((B w + round_away(U / 8) (2048 - w)) / 2048), -512, 511).
 * The six coefficients are k11, k12, k21, k22, k01 and k02 of a 3x3 matrix
 * whose first column is (1, 0, 0). A version-8 group, or another level, is
 * UNSUPPORTED. */
int nikon_scene_version9_kernel(int group, int blend, int *weight_q11, int16_t kernel_q8[32][6]);

/* Transform one finite signed/HDR RGB triple, preserving the output on error. */
int nikon_scene_apply(const nikon_scene_state *state, const double in[3],
                      double out[3]);

/* Transform float RGBA and copy alpha bits; failed transforms zero RGB.
 * Null arguments return INVALID and clear any available output. */
int nikon_scene_pixel(const nikon_scene_state *state, const float in[4],
                      float out[4]);

#ifdef __cplusplus
}
#endif

#endif
