/* Exercise the built colorin module's actual legacy_params entry point.
 * This is an ABI harness, not a complete GUI or pixelpipe history test. */
#include "develop/imageop.h"
#include "common/colorspaces.h"
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct stock_v7_t
{
  dt_colorspaces_color_profile_type_t type;
  char filename[512];
  dt_iop_color_intent_t intent;
  int normalize;
  gboolean blue_mapping;
  dt_colorspaces_color_profile_type_t type_work;
  char filename_work[512];
} stock_v7_t;

typedef struct stock_v8_t
{
  stock_v7_t v7;
  gboolean output_rgb;
} stock_v8_t;

typedef struct v1009_params_t
{
  stock_v8_t v8;
  gboolean nikon_scene;
} v1009_params_t;

typedef struct stock_v3_t
{
  char iccprofile[100];
  dt_iop_color_intent_t intent;
  int normalize;
  gboolean blue_mapping;
} stock_v3_t;
typedef struct stock_v5_t
{
  dt_colorspaces_color_profile_type_t type;
  char filename[100];
  dt_iop_color_intent_t intent;
  int normalize;
  gboolean blue_mapping;
  dt_colorspaces_color_profile_type_t type_work;
  char filename_work[100];
} stock_v5_t;

typedef int (*migrate_fn)(dt_iop_module_t *, const void *, int, void **, int32_t *, int *);

int main(int argc, char **argv)
{
  if(argc != 2) return 2;
  void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
  if(!library) { fprintf(stderr, "%s\n", dlerror()); return 2; }
  migrate_fn migrate = (migrate_fn)dlsym(library, "legacy_params");
  if(!migrate) { fprintf(stderr, "legacy_params unavailable\n"); return 2; }
  if(sizeof(stock_v7_t) != 1044 || sizeof(stock_v8_t) != 1048 || sizeof(v1009_params_t) != 1052)
  { fprintf(stderr, "unexpected parameter record sizes\n"); return 2; }
  stock_v7_t old;
  memset(&old, 0, sizeof(old));
  old.type = DT_COLORSPACE_STANDARD_MATRIX;
  old.type_work = DT_COLORSPACE_LIN_REC2020;
  old.intent = DT_INTENT_PERCEPTUAL;
  old.normalize = 2;
  old.blue_mapping = TRUE;
  memcpy(old.filename, "retained-input.icc", sizeof("retained-input.icc"));
  memcpy(old.filename_work, "retained-working.icc", sizeof("retained-working.icc"));
  void *result = NULL;
  int32_t size = 0;
  int version = 0;
  /* Stock's own step: an edit from before version 8 keeps the Lab output. */
  if(migrate(NULL, &old, 7, &result, &size, &version) != 0 || !result
     || size != (int32_t)sizeof(stock_v8_t) || version != 8
     || memcmp(result, &old, sizeof(old)) != 0 || ((stock_v8_t *)result)->output_rgb != FALSE)
  {
    fprintf(stderr, "stock v7 migration failed or changed stored values\n");
    free(result);
    return 1;
  }
  free(result);

  /* 8 -> 1009 keeps every stock byte, output_rgb included, with Nikon off. */
  for(int rgb = 0; rgb <= 1; rgb++)
  {
    const stock_v8_t saved = { .v7 = old, .output_rgb = rgb };
    result = NULL;
    if(migrate(NULL, &saved, 8, &result, &size, &version) != 0 || !result
       || size != (int32_t)sizeof(v1009_params_t) || version != 1009
       || memcmp(result, &saved, sizeof(saved)) != 0 || ((v1009_params_t *)result)->nikon_scene != FALSE)
    {
      fprintf(stderr, "v8 migration with output_rgb %d failed or changed stored values\n", rgb);
      free(result);
      return 1;
    }
    free(result);
  }

  /* Drive the real host migration loop: older version -> 7 -> 8 -> 1009.
   * A minimal profile registry makes the v5/v6 stock work-profile lookup real. */
  dt_colorspaces_t profiles = { 0 };
  dt_colorspaces_color_profile_t work = { .type = DT_COLORSPACE_LIN_REC2020, .work_pos = 0 };
  GList profile_node = { .data = &work };
  profiles.profiles = &profile_node;
  darktable.color_profiles = &profiles;
  dt_iop_module_t module = { 0 };
  module.legacy_params = migrate;
  const stock_v3_t early = { .iccprofile = "cmatrix", .intent = DT_INTENT_PERCEPTUAL,
                             .normalize = 2, .blue_mapping = TRUE };
  const stock_v5_t middle = { .type = DT_COLORSPACE_STANDARD_MATRIX,
                              .intent = DT_INTENT_PERCEPTUAL, .normalize = 2,
                              .blue_mapping = TRUE, .type_work = DT_COLORSPACE_LIN_REC2020 };
  const stock_v8_t current = { .v7 = old, .output_rgb = TRUE };
  for(int v = 1; v <= 8; v++)
  {
    const void *source = v <= 3 ? (const void *)&early : v <= 5 ? (const void *)&middle
                         : v <= 7 ? (const void *)&old : (const void *)&current;
    const int source_size = v <= 3 ? sizeof(early) : v <= 5 ? sizeof(middle)
                            : v <= 7 ? sizeof(old) : sizeof(current);
    v1009_params_t migrated;
    memset(&migrated, 0xa5, sizeof(migrated));
    void *dest = &migrated;
    if(dt_iop_legacy_params(&module, source, source_size, v, &dest, 1009) != 0
       || migrated.v8.v7.type != DT_COLORSPACE_STANDARD_MATRIX || migrated.nikon_scene != FALSE
       || migrated.v8.output_rgb != (v == 8) || migrated.v8.v7.intent != DT_INTENT_PERCEPTUAL)
    {
      fprintf(stderr, "actual host migration chain failed for v%d\n", v);
      return 1;
    }
  }

  /* 1007 and 1008 are private pre-release Nikon records. They and 1009 have
   * the sizes of stock's 8 and of 1009, so only the version tells them apart.
   * The host never asks the module about a newer version than its own. */
  v1009_params_t record = { .v8 = current, .nikon_scene = TRUE };
  const int unsupported[] = { 0, 9, 999, 1006, 1007, 1008, 1010 };
  for(size_t i = 0; i < sizeof(unsupported) / sizeof(unsupported[0]); i++)
  {
    result = NULL;
    if(migrate(NULL, &record, unsupported[i], &result, &size, &version) != 1 || result)
    {
      fprintf(stderr, "unsupported version %d was accepted\n", unsupported[i]);
      free(result);
      return 1;
    }
    v1009_params_t migrated;
    void *dest = &migrated;
    if(unsupported[i] && unsupported[i] < 1009
       && dt_iop_legacy_params(&module, &record, sizeof(record), unsupported[i], &dest, 1009) == 0)
    {
      fprintf(stderr, "the host's migration accepted unsupported version %d\n", unsupported[i]);
      return 1;
    }
  }
  darktable.color_profiles = NULL;
  dlclose(library);
  puts("PASS actual host/colorin migration: v1-v8 migrated to 1009 with Nikon off and every v8 byte kept, "
       "9, 1006-1008 and 1010 rejected");
  return 0;
}
