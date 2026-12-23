/* Nikon colour-data stream translation tables from ExifTool 12.76 Nikon.pm,
 * by Phil Harvey, SHA-256
 * 48b9fd4629c7785b9259495cad3c91ad3006e89599734c603e19bfd732da7640.
 * ExifTool is distributed under the Artistic License or GPL-1+. */
#include "nikon_nef.h"
#include "nikon_scene.h"
#include <limits.h>
#include <math.h>
#include <string.h>
static const unsigned char xlat0[256] = {
    0xc1, 0xbf, 0x6d, 0x0d, 0x59, 0xc5, 0x13, 0x9d, 0x83, 0x61, 0x6b, 0x4f, 0xc7, 0x7f, 0x3d, 0x3d,
    0x53, 0x59, 0xe3, 0xc7, 0xe9, 0x2f, 0x95, 0xa7, 0x95, 0x1f, 0xdf, 0x7f, 0x2b, 0x29, 0xc7, 0x0d,
    0xdf, 0x07, 0xef, 0x71, 0x89, 0x3d, 0x13, 0x3d, 0x3b, 0x13, 0xfb, 0x0d, 0x89, 0xc1, 0x65, 0x1f,
    0xb3, 0x0d, 0x6b, 0x29, 0xe3, 0xfb, 0xef, 0xa3, 0x6b, 0x47, 0x7f, 0x95, 0x35, 0xa7, 0x47, 0x4f,
    0xc7, 0xf1, 0x59, 0x95, 0x35, 0x11, 0x29, 0x61, 0xf1, 0x3d, 0xb3, 0x2b, 0x0d, 0x43, 0x89, 0xc1,
    0x9d, 0x9d, 0x89, 0x65, 0xf1, 0xe9, 0xdf, 0xbf, 0x3d, 0x7f, 0x53, 0x97, 0xe5, 0xe9, 0x95, 0x17,
    0x1d, 0x3d, 0x8b, 0xfb, 0xc7, 0xe3, 0x67, 0xa7, 0x07, 0xf1, 0x71, 0xa7, 0x53, 0xb5, 0x29, 0x89,
    0xe5, 0x2b, 0xa7, 0x17, 0x29, 0xe9, 0x4f, 0xc5, 0x65, 0x6d, 0x6b, 0xef, 0x0d, 0x89, 0x49, 0x2f,
    0xb3, 0x43, 0x53, 0x65, 0x1d, 0x49, 0xa3, 0x13, 0x89, 0x59, 0xef, 0x6b, 0xef, 0x65, 0x1d, 0x0b,
    0x59, 0x13, 0xe3, 0x4f, 0x9d, 0xb3, 0x29, 0x43, 0x2b, 0x07, 0x1d, 0x95, 0x59, 0x59, 0x47, 0xfb,
    0xe5, 0xe9, 0x61, 0x47, 0x2f, 0x35, 0x7f, 0x17, 0x7f, 0xef, 0x7f, 0x95, 0x95, 0x71, 0xd3, 0xa3,
    0x0b, 0x71, 0xa3, 0xad, 0x0b, 0x3b, 0xb5, 0xfb, 0xa3, 0xbf, 0x4f, 0x83, 0x1d, 0xad, 0xe9, 0x2f,
    0x71, 0x65, 0xa3, 0xe5, 0x07, 0x35, 0x3d, 0x0d, 0xb5, 0xe9, 0xe5, 0x47, 0x3b, 0x9d, 0xef, 0x35,
    0xa3, 0xbf, 0xb3, 0xdf, 0x53, 0xd3, 0x97, 0x53, 0x49, 0x71, 0x07, 0x35, 0x61, 0x71, 0x2f, 0x43,
    0x2f, 0x11, 0xdf, 0x17, 0x97, 0xfb, 0x95, 0x3b, 0x7f, 0x6b, 0xd3, 0x25, 0xbf, 0xad, 0xc7, 0xc5,
    0xc5, 0xb5, 0x8b, 0xef, 0x2f, 0xd3, 0x07, 0x6b, 0x25, 0x49, 0x95, 0x25, 0x49, 0x6d, 0x71, 0xc7};
static const unsigned char xlat1[256] = {
    0xa7, 0xbc, 0xc9, 0xad, 0x91, 0xdf, 0x85, 0xe5, 0xd4, 0x78, 0xd5, 0x17, 0x46, 0x7c, 0x29, 0x4c,
    0x4d, 0x03, 0xe9, 0x25, 0x68, 0x11, 0x86, 0xb3, 0xbd, 0xf7, 0x6f, 0x61, 0x22, 0xa2, 0x26, 0x34,
    0x2a, 0xbe, 0x1e, 0x46, 0x14, 0x68, 0x9d, 0x44, 0x18, 0xc2, 0x40, 0xf4, 0x7e, 0x5f, 0x1b, 0xad,
    0x0b, 0x94, 0xb6, 0x67, 0xb4, 0x0b, 0xe1, 0xea, 0x95, 0x9c, 0x66, 0xdc, 0xe7, 0x5d, 0x6c, 0x05,
    0xda, 0xd5, 0xdf, 0x7a, 0xef, 0xf6, 0xdb, 0x1f, 0x82, 0x4c, 0xc0, 0x68, 0x47, 0xa1, 0xbd, 0xee,
    0x39, 0x50, 0x56, 0x4a, 0xdd, 0xdf, 0xa5, 0xf8, 0xc6, 0xda, 0xca, 0x90, 0xca, 0x01, 0x42, 0x9d,
    0x8b, 0x0c, 0x73, 0x43, 0x75, 0x05, 0x94, 0xde, 0x24, 0xb3, 0x80, 0x34, 0xe5, 0x2c, 0xdc, 0x9b,
    0x3f, 0xca, 0x33, 0x45, 0xd0, 0xdb, 0x5f, 0xf5, 0x52, 0xc3, 0x21, 0xda, 0xe2, 0x22, 0x72, 0x6b,
    0x3e, 0xd0, 0x5b, 0xa8, 0x87, 0x8c, 0x06, 0x5d, 0x0f, 0xdd, 0x09, 0x19, 0x93, 0xd0, 0xb9, 0xfc,
    0x8b, 0x0f, 0x84, 0x60, 0x33, 0x1c, 0x9b, 0x45, 0xf1, 0xf0, 0xa3, 0x94, 0x3a, 0x12, 0x77, 0x33,
    0x4d, 0x44, 0x78, 0x28, 0x3c, 0x9e, 0xfd, 0x65, 0x57, 0x16, 0x94, 0x6b, 0xfb, 0x59, 0xd0, 0xc8,
    0x22, 0x36, 0xdb, 0xd2, 0x63, 0x98, 0x43, 0xa1, 0x04, 0x87, 0x86, 0xf7, 0xa6, 0x26, 0xbb, 0xd6,
    0x59, 0x4d, 0xbf, 0x6a, 0x2e, 0xaa, 0x2b, 0xef, 0xe6, 0x78, 0xb6, 0x4e, 0xe0, 0x2f, 0xdc, 0x7c,
    0xbe, 0x57, 0x19, 0x32, 0x7e, 0x2a, 0xd0, 0xb8, 0xba, 0x29, 0x00, 0x3c, 0x52, 0x7d, 0xa8, 0x49,
    0x3b, 0x2d, 0xeb, 0x25, 0x49, 0xfa, 0xa3, 0xaa, 0x39, 0xa7, 0xc5, 0xa7, 0x50, 0x11, 0x36, 0xfb,
    0xc6, 0x67, 0x4a, 0xf5, 0xa5, 0x12, 0x65, 0x7e, 0xb0, 0xdf, 0xaf, 0x4e, 0xb3, 0x61, 0x7f, 0x2f};
typedef struct
{
  const unsigned char *p;
  size_t n;
} span;
typedef struct
{
  uint16_t type;
  uint32_t count;
  span value;
} entry;
static int within(span s, size_t off, size_t n)
{
  return off <= s.n && n <= s.n - off;
}
static uint16_t u16(const unsigned char *p)
{
  return (uint16_t)(p[0] | (unsigned)p[1] << 8);
}
static uint32_t u32(const unsigned char *p)
{
  return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
static int read_ifd(span s, uint32_t offset, uint16_t tag, entry *out)
{
  if(!within(s, offset, 2))
    return NIKON_NEF_TRUNCATED;
  unsigned count = u16(s.p + offset);
  if(count > 512)
    return NIKON_NEF_UNSUPPORTED;
  size_t start = (size_t)offset + 2, bytes = (size_t)count * 12 + 4;
  if(!within(s, start, bytes))
    return NIKON_NEF_TRUNCATED;
  int found = 0;
  for(unsigned i = 0; i < count; i++)
  {
    const unsigned char *p = s.p + start + i * 12;
    if(u16(p) != tag)
      continue;
    if(found++)
      return NIKON_NEF_INVALID;
    unsigned type = u16(p + 2);
    uint32_t items = u32(p + 4);
    size_t unit;
    switch(type)
    {
    case 1:
    case 2:
    case 7:
      unit = 1;
      break;
    case 3:
    case 8:
      unit = 2;
      break;
    case 4:
    case 9:
      unit = 4;
      break;
    case 5:
    case 10:
      unit = 8;
      break;
    default:
      return NIKON_NEF_UNSUPPORTED;
    }
    if(items > SIZE_MAX / unit)
      return NIKON_NEF_INVALID;
    size_t len = (size_t)items * unit;
    if(len > 16 * 1024 * 1024)
      return NIKON_NEF_UNSUPPORTED;
    size_t off = len <= 4 ? (size_t)(p + 8 - s.p) : u32(p + 8);
    if(!within(s, off, len))
      return NIKON_NEF_TRUNCATED;
    out->type = type;
    out->count = items;
    out->value.p = s.p + off;
    out->value.n = len;
  }
  return found ? NIKON_NEF_OK : NIKON_NEF_MISSING;
}
static int ascii_equals(entry e, const char *text)
{
  size_t n = strlen(text);
  return e.type == 2 && e.value.n == n + 1 && !memcmp(e.value.p, text, n + 1);
}
static int scalar(entry e, uint32_t *out)
{
  if(e.type != 4 || e.count != 1)
    return 0;
  *out = u32(e.value.p);
  return 1;
}
/* A build compiled with NIKON_NEF_ADMIT_Z8=0, as the tests' refusing variant
 * is, refuses the Z 8's files as it refuses any unsupported model. The other
 * version-9 models do not depend on it. */
#ifndef NIKON_NEF_ADMIT_Z8
#define NIKON_NEF_ADMIT_Z8 1
#endif
/* The colour-record layouts: the version-8 bodies' 3,316-byte record and the
 * version-9 bodies' 166-byte 0803 record, with the offsets of the body matrix
 * and the gate word in the decrypted record. */
typedef struct
{
  uint32_t length;
  size_t body, gate;
} record_layout;
static const record_layout layout_0802 = {3316, 0x2C, 0x3E}, layout_0803 = {166, 0x90, 0x3A};
/* The supported EXIF models by colour group. A version-9 body writes the 0803
 * record and must carry a recognized WhiteBalance text. The NIKON ZR and NIKON
 * Z70 are left out: none of their files has been tested. */
static const struct
{
  const char *name;
  int group;
  int zero_reads_0800;
  int version9;
  int admitted;
} models[] = {
    {"NIKON Z 7", NIKON_SCENE_Z7, 1, 0, 1},   {"NIKON Z 7_2", NIKON_SCENE_Z7, 0, 0, 1},
    {"NIKON Z 6", NIKON_SCENE_Z6, 1, 0, 1},   {"NIKON Z 6_2", NIKON_SCENE_Z6, 0, 0, 1},
    {"NIKON D780", NIKON_SCENE_Z6, 0, 0, 1},  {"NIKON Z 50", NIKON_SCENE_Z50, 0, 0, 1},
    {"NIKON Z fc", NIKON_SCENE_Z50, 0, 0, 1}, {"NIKON Z 30", NIKON_SCENE_Z50, 0, 0, 1},
    {"NIKON Z 5", NIKON_SCENE_Z5, 0, 0, 1},   {"NIKON Z 8", NIKON_SCENE_Z8, 0, 1, NIKON_NEF_ADMIT_Z8},
    {"NIKON Z 9", NIKON_SCENE_Z8, 0, 1, 1},   {"NIKON Z6_3", NIKON_SCENE_Z6III, 0, 1, 1},
    {"NIKON Z f", NIKON_SCENE_ZF, 0, 1, 1},   {"NIKON Z5_2", NIKON_SCENE_ZF, 0, 1, 1},
    {"NIKON Z5_2C", NIKON_SCENE_ZF, 0, 1, 1}, {"NIKON Z50_2", NIKON_SCENE_Z50II, 0, 1, 1}};
/* Record versions 0800, 0801, 0802 and 0228 share the key scheme and the
 * offsets of the body matrix and the gate word. For the Z 7 and Z 6, a record
 * whose first byte is 0 is read as 0800. 0803 has the same key scheme and its
 * own layout. */
static int colour_version(const unsigned char *version, int zero_reads_0800, int version9)
{
  if(version9)
    return !memcmp(version, "0803", 4);
  return !memcmp(version, "0800", 4) || !memcmp(version, "0801", 4) || !memcmp(version, "0802", 4)
         || !memcmp(version, "0228", 4) || (zero_reads_0800 && version[0] == 0);
}
/* The code of a MakerNote WhiteBalance text. Patterns are tested in this order
 * as prefixes; digits followed by 'K' give 8. Unrecognized text gives -1. */
static int wb_text_code(const unsigned char *value, size_t size)
{
  static const struct
  {
    const char *pattern;
    int code;
  } codes[] = {{"AUTO1", 17}, {"AUTO2", 18}, {"AUTO0", 20}, {"AUTO", 0}, {"NATURAL AUTO", 21},
               {"INCANDESCENT", 1}, {"FLUORESCENT", 2}, {"SUNNY", 3}, {"FLASH", 4}, {"SHADE", 5},
               {"CLOUDY", 6}, {"WHITE PRESET", 7}, {"PRESET0", 7}, {"PRESET1", 23}, {"PRESET2", 39},
               {"PRESET3", 55}, {"PRESET4", 71}, {"PRESET5", 87}, {"PRESET6", 103},
               {"APPCUSTOM", 9}, {"SODIUM LAMP", 10}, {"WARM WHT FL", 11}, {"WHITE FL", 12},
               {"COOL WHT FL", 13}, {"DAY WHITE FL", 14}, {"DAYLIGHT FL", 15},
               {"MERCURY LAMP", 16}, {"UNDERWATER", 19}, {"PRESET 1", 23}, {"PRESET 2", 39},
               {"PRESET 3", 55}, {"PRESET", 7}};
  size_t length = 0, digits = 0;
  while(length < size && value[length]) length++;
  for(size_t i = 0; i < sizeof(codes) / sizeof(codes[0]); i++)
  {
    const size_t n = strlen(codes[i].pattern);
    if(length >= n && !memcmp(value, codes[i].pattern, n))
      return codes[i].code;
  }
  while(digits < length && digits < 12 && value[digits] >= '0' && value[digits] <= '9') digits++;
  if(digits && digits < 12 && digits < length && value[digits] == 'K')
    return 8;
  return -1;
}
int nikon_nef_parse(const unsigned char *data, size_t size, nikon_nef_metadata *out)
{
  span file = {data, size}, maker;
  entry e;
  uint32_t ifd, exif, serial = 0, shutter;
  size_t model = 0;
  const size_t model_count = sizeof(models) / sizeof(models[0]);
  int rc;
  nikon_nef_metadata result;
  if(!data || !out)
    return NIKON_NEF_INVALID;
  if(!within(file, 0, 8))
    return NIKON_NEF_TRUNCATED;
  if(memcmp(data, "II\x2a\0", 4))
    return NIKON_NEF_UNSUPPORTED;
  ifd = u32(data + 4);
  if(!ifd)
    return NIKON_NEF_INVALID;
#define GET(S, I, T)                                                                               \
  do                                                                                               \
  {                                                                                                \
    rc = read_ifd((S), (I), (T), &e);                                                              \
    if(rc)                                                                                         \
      return rc;                                                                                   \
  } while(0)
  GET(file, ifd, 0x010f);
  if(!ascii_equals(e, "NIKON CORPORATION"))
    return NIKON_NEF_UNSUPPORTED;
  GET(file, ifd, 0x0110);
  while(model < model_count && !ascii_equals(e, models[model].name))
    model++;
  if(model == model_count || !models[model].admitted)
    return NIKON_NEF_UNSUPPORTED;
  const int version9 = models[model].version9;
  const record_layout *layout = version9 ? &layout_0803 : &layout_0802;
  GET(file, ifd, 0x8769);
  if(!scalar(e, &exif) || !exif)
    return NIKON_NEF_INVALID;
  GET(file, exif, 0x927c);
  if(e.type != 7 || e.value.n < 18)
    return NIKON_NEF_UNSUPPORTED;
  if(memcmp(e.value.p, "Nikon\0\2\21\0\0", 10) || memcmp(e.value.p + 10, "II\x2a\0\10\0\0\0", 8))
    return NIKON_NEF_UNSUPPORTED;
  maker.p = e.value.p + 10;
  maker.n = e.value.n - 10;
  GET(maker, 8, 0x001d);
  if(e.type != 2 || e.value.n < 2 || e.value.p[e.value.n - 1] != 0)
    return NIKON_NEF_INVALID;
  for(size_t i = 0; i < e.value.n - 1; i++)
  {
    unsigned v = e.value.p[i] - '0';
    if(v > 9 || serial > (UINT32_MAX - v) / 10)
      return NIKON_NEF_INVALID;
    serial = serial * 10 + v;
  }
  GET(maker, 8, 0x00a7);
  if(!scalar(e, &shutter))
    return NIKON_NEF_INVALID;
  GET(maker, 8, 0x000c);
  if(e.type != 5 || e.count != 4)
    return NIKON_NEF_UNSUPPORTED;
  memset(&result, 0, sizeof(result));
  result.group = models[model].group;
  for(int i = 0; i < 4; i++)
  {
    uint32_t num = u32(e.value.p + 8 * i), den = u32(e.value.p + 8 * i + 4);
    if(!den)
      return NIKON_NEF_INVALID;
    if(i < 2)
    {
      /* darktable's white balance stores gains as binary32. Rounding here
       * keeps the as-shot key equal to the key of the stored gains: a
       * rational just below a Q9 boundary can round onto it. */
      double v = (double)(float)((double)num / (double)den);
      if(!isfinite(v) || v <= 0)
        return NIKON_NEF_INVALID;
      result.as_shot_rgb[i ? 2 : 0] = v;
    }
  }
  result.as_shot_rgb[1] = 1.0;
  /* A version-8 body without the tag, or with unrecognized text, gets the
   * manual code 3; a version-9 body must carry a recognized code, and its
   * ASCII text must end with TIFF's NUL. */
  rc = read_ifd(maker, 8, 0x0005, &e);
  if(rc == NIKON_NEF_MISSING && !version9)
    result.as_shot_auxiliary = 3;
  else if(rc)
    return rc;
  else if(e.type != 2 && e.type != 7)
    return NIKON_NEF_UNSUPPORTED;
  else if(version9 && e.type == 2 && (!e.value.n || e.value.p[e.value.n - 1] != 0))
    return NIKON_NEF_INVALID;
  else
  {
    const int code = wb_text_code(e.value.p, e.value.n);
    if(code < 0 && version9)
      return NIKON_NEF_UNSUPPORTED;
    result.as_shot_auxiliary = code < 0 ? 3 : code;
  }
  GET(maker, 8, 0x0097);
  if(e.type != 7 || e.count != layout->length
     || !colour_version(e.value.p, models[model].zero_reads_0800, version9))
    return NIKON_NEF_UNSUPPORTED;
  unsigned char ci = xlat0[serial & 255],
                key = (unsigned char)(shutter ^ (shutter >> 8) ^ (shutter >> 16) ^ (shutter >> 24));
  /* Decrypt from +4 through the end of the body matrix and the gate word,
   * whichever comes later: +0x3f for the 0802 layout, +0xa1 for 0803. */
  const size_t body_end = layout->body + 18, gate_end = layout->gate + 2;
  const size_t end = body_end > gate_end ? body_end : gate_end;
  unsigned char cj = xlat1[key], ck = 0x60, plain[0x90 + 18];
  if(end > sizeof(plain) || end > e.count)
    return NIKON_NEF_INVALID;
  for(size_t i = 4; i < end; i++)
  {
    cj = (unsigned char)(cj + ci * ck);
    ck++;
    plain[i] = e.value.p[i] ^ cj;
  }
  for(int i = 0; i < 10; i++)
  {
    uint16_t x = u16(plain + (i < 9 ? layout->body + 2 * i : layout->gate));
    const int16_t word = x < 32768 ? (int16_t)x : (int16_t)((int)x - 65536);
    if(i < 9)
      result.body_q14[i] = word;
    else
      result.as_shot_gate = word;
  }
  *out = result;
  return NIKON_NEF_OK;
#undef GET
}
