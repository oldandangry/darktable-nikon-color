#ifndef NIKON_NEF_H
#define NIKON_NEF_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* group is the enum nikon_scene_group value of the EXIF model. body_q14 is
 * the camera's own 3x3 colour correction, the body matrix, from the decrypted
 * MakerNote colour record (tag 0x0097): at +0x2C in the 3,316-byte version-8
 * record, +0x90 in the 166-byte version-9 one (0803).
 * as_shot_rgb holds the WB_RBLevels gains, green 1, rounded to the binary32
 * values darktable's white balance stores. as_shot_auxiliary and as_shot_gate
 * complete the as-shot selector inputs: the code of the MakerNote WhiteBalance
 * text (tag 0x0005) and the signed gate word (record +0x3E, or +0x3A in 0803).
 * A version-8 body without the tag, or with unrecognized text, gets 3; a
 * version-9 body must carry a recognized code, and its ASCII text must end
 * with a NUL. A WhiteBalance tag that is not ASCII or undefined is
 * unsupported. The Z 8 is admitted unless the reader is built with
 * NIKON_NEF_ADMIT_Z8=0. */
typedef struct nikon_nef_metadata
{
  int group;
  int16_t body_q14[9];
  double as_shot_rgb[3];
  int as_shot_auxiliary;
  int as_shot_gate;
} nikon_nef_metadata;

enum nikon_nef_status
{
  NIKON_NEF_OK = 0,
  NIKON_NEF_INVALID = 1,
  NIKON_NEF_UNSUPPORTED = 2,
  NIKON_NEF_MISSING = 3,
  NIKON_NEF_TRUNCATED = 4
};

/* Parse the bounded little-endian MakerNote fields of a supported Nikon model. */
int nikon_nef_parse(const unsigned char *data, size_t size,
                    nikon_nef_metadata *out);

#ifdef __cplusplus
}
#endif

#endif
