/* Native Windows module-parameter probe for the private darktable host copy.
 * The build's exact colorin compile command supplies the official module and
 * introspection headers; no foreign parameter struct is recreated here. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#include "common/colorspaces.h"
#include "common/introspection.h"

/* The build's gettext compatibility header redirects stdio names. This probe
 * is a standalone native executable and deliberately uses the CRT functions. */
#ifdef fprintf
#undef fprintf
#endif
#ifdef fwprintf
#undef fwprintf
#endif
#ifdef printf
#undef printf
#endif

typedef dt_introspection_t *(*get_introspection_fn)(void);
typedef void *(*get_p_fn)(const void *param, const char *name);
typedef dt_introspection_field_t *(*get_f_fn)(const char *name);

static void usage(void)
{
  fwprintf(stderr, L"usage: windows_probe.exe --module DLL --core DLL --host-bin DIR [--input BLOB] [--output BLOB] [--describe] [--nikon-colorin] [--set name=int:value|float:value]...\n");
}

static int ascii_arg(const wchar_t *wide, char *out, size_t size)
{
  const int needed = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1,
                                        out, (int)size, NULL, NULL);
  return needed > 0 && (size_t)needed <= size;
}

static int field_ptr(dt_introspection_t *info, get_p_fn get_param, get_f_fn get_field,
                     unsigned char *params, const char *name,
                     dt_introspection_type_t expected, void **address)
{
  dt_introspection_field_t *field = get_field(name);
  void *pointer = get_param(params, name);
  if(!field || !pointer || field->header.offset > info->size
     || field->header.size > info->size - field->header.offset
     || field->header.size == 0
     || (uintptr_t)pointer < (uintptr_t)params
     || (uintptr_t)pointer + field->header.size > (uintptr_t)params + info->size
     || pointer != params + field->header.offset
     || field->header.type != expected)
  {
    fprintf(stderr, "missing or incompatible introspection field: %s\n", name);
    return 0;
  }
  *address = pointer;
  return 1;
}

static int set_int(dt_introspection_t *info, get_p_fn get_param, get_f_fn get_field,
                   unsigned char *params, const char *name, int value)
{
  void *pointer = NULL;
  dt_introspection_field_t *field = get_field(name);
  if(!field || field->header.size != sizeof(int))
  {
    fprintf(stderr, "introspection field is not an int-sized field: %s\n", name);
    return 0;
  }
  if(field->header.type != DT_INTROSPECTION_TYPE_INT
     && field->header.type != DT_INTROSPECTION_TYPE_ENUM
     && field->header.type != DT_INTROSPECTION_TYPE_BOOL)
  {
    fprintf(stderr, "introspection field is not int/enum/bool: %s\n", name);
    return 0;
  }
  if(!field_ptr(info, get_param, get_field, params, name, field->header.type, &pointer)) return 0;
  memcpy(pointer, &value, sizeof(value));
  return 1;
}

static int set_float(dt_introspection_t *info, get_p_fn get_param, get_f_fn get_field,
                     unsigned char *params, const char *name, float value)
{
  void *pointer = NULL;
  if(!field_ptr(info, get_param, get_field, params, name,
                DT_INTROSPECTION_TYPE_FLOAT, &pointer)
     || get_field(name)->header.size != sizeof(float)) return 0;
  memcpy(pointer, &value, sizeof(value));
  return 1;
}

static int patch_spec(dt_introspection_t *info, get_p_fn get_param, get_f_fn get_field,
                      unsigned char *params, const wchar_t *spec)
{
  wchar_t wide_name[128];
  char name[128];
  const wchar_t *equals = wcschr(spec, L'=');
  const wchar_t *colon = equals ? wcschr(equals + 1, L':') : NULL;
  if(!equals || !colon || equals == spec || (size_t)(equals - spec) >= 128)
  {
    fwprintf(stderr, L"invalid field specification: %ls\n", spec);
    return 0;
  }
  wmemcpy(wide_name, spec, (size_t)(equals - spec));
  wide_name[equals - spec] = L'\0';
  if(!ascii_arg(wide_name, name, sizeof(name))) return 0;
  if(wcscmp(equals + 1, L"int") == 0 ||
     ((size_t)(colon - equals - 1) == 3 && wmemcmp(equals + 1, L"int", 3) == 0))
  {
    wchar_t *end = NULL;
    long value = wcstol(colon + 1, &end, 10);
    if(!end || *end || value < INT32_MIN || value > INT32_MAX) return 0;
    return set_int(info, get_param, get_field, params, name, (int)value);
  }
  if((size_t)(colon - equals - 1) == 5 && wmemcmp(equals + 1, L"float", 5) == 0)
  {
    wchar_t *end = NULL;
    float value = wcstof(colon + 1, &end);
    if(!end || *end || !isfinite(value)) return 0;
    return set_float(info, get_param, get_field, params, name, value);
  }
  fwprintf(stderr, L"unsupported setter type in: %ls\n", spec);
  return 0;
}

int wmain(int argc, wchar_t **argv)
{
  const wchar_t *module_path = NULL, *core_path = NULL, *host_bin = NULL, *input_path = NULL, *output_path = NULL;
  const wchar_t *sets[32];
  int set_count = 0, describe = 0, nikon_colorin = 0;
  for(int i = 1; i < argc; i++)
  {
    if(!wcscmp(argv[i], L"--module") && i + 1 < argc) module_path = argv[++i];
    else if(!wcscmp(argv[i], L"--host-bin") && i + 1 < argc) host_bin = argv[++i];
    else if(!wcscmp(argv[i], L"--core") && i + 1 < argc) core_path = argv[++i];
    else if(!wcscmp(argv[i], L"--input") && i + 1 < argc) input_path = argv[++i];
    else if(!wcscmp(argv[i], L"--output") && i + 1 < argc) output_path = argv[++i];
    else if(!wcscmp(argv[i], L"--set") && i + 1 < argc && set_count < 32) sets[set_count++] = argv[++i];
    else if(!wcscmp(argv[i], L"--describe")) describe = 1;
    else if(!wcscmp(argv[i], L"--nikon-colorin")) nikon_colorin = 1;
    else { usage(); return 2; }
  }
  if(!module_path || !core_path || !host_bin || (!describe && !output_path)) { usage(); return 2; }

  wchar_t module_dir[32768];
  wcsncpy(module_dir, module_path, sizeof(module_dir) / sizeof(module_dir[0]) - 1);
  module_dir[sizeof(module_dir) / sizeof(module_dir[0]) - 1] = L'\0';
  wchar_t *slash = wcsrchr(module_dir, L'\\');
  if(!slash) slash = wcsrchr(module_dir, L'/');
  if(slash) *slash = L'\0';
  (void)SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_USER_DIRS);
  (void)AddDllDirectory(module_dir);
  (void)AddDllDirectory(host_bin);
  if(!SetDllDirectoryW(host_bin))
  { fprintf(stderr, "SetDllDirectoryW failed: %lu\n", GetLastError()); return 12; }
  if(GetFileAttributesW(module_path) == INVALID_FILE_ATTRIBUTES
     || GetFileAttributesW(host_bin) == INVALID_FILE_ATTRIBUTES)
  { fprintf(stderr, "module or host directory path is inaccessible: %lu\n", GetLastError()); return 13; }
  HMODULE core = LoadLibraryExW(core_path, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
  if(!core) { fwprintf(stderr, L"LoadLibraryExW core failed: %lu\n", GetLastError()); return 3; }
  wchar_t loaded_core[32768];
  if(!GetModuleFileNameW(core, loaded_core, (DWORD)(sizeof(loaded_core) / sizeof(loaded_core[0]))))
  { fprintf(stderr, "GetModuleFileNameW failed: %lu\n", GetLastError()); return 14; }
  fwprintf(stderr, L"loaded core: %ls\n", loaded_core);
  HMODULE module = LoadLibraryExW(module_path, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
  if(!module) { fwprintf(stderr, L"LoadLibraryExW failed: %lu\n", GetLastError()); return 3; }
  get_introspection_fn get_info = (get_introspection_fn)GetProcAddress(module, "get_introspection");
  get_p_fn get_param = (get_p_fn)GetProcAddress(module, "get_p");
  get_f_fn get_field = (get_f_fn)GetProcAddress(module, "get_f");
  if(!get_info || !get_param || !get_field) { fprintf(stderr, "module misses introspection exports\n"); return 4; }
  dt_introspection_t *info = get_info();
  if(!info || info->size == 0 || info->size > 65536 || !info->field)
  { fprintf(stderr, "invalid introspection descriptor\n"); return 5; }

  if(describe)
  {
    printf("{\"api_version\":%d,\"params_version\":%d,\"type_name\":\"%s\",\"size\":%zu}\n",
           info->api_version, info->params_version, info->type_name ? info->type_name : "",
           info->size);
    if(!nikon_colorin && set_count == 0) return 0;
  }
  unsigned char *params = (unsigned char *)calloc(info->size, 1);
  if(!params) return 6;
  if(input_path)
  {
    FILE *input = _wfopen(input_path, L"rb");
    if(!input || fread(params, 1, info->size, input) != info->size || fgetc(input) != EOF)
    { if(input) fclose(input); fprintf(stderr, "input blob size differs from introspection size\n"); return 7; }
    fclose(input);
  }
  if(nikon_colorin)
  {
    if(info->params_version != 1009)
    { fprintf(stderr, "colorin params version is not 1009\n"); return 8; }
    if(!set_int(info, get_param, get_field, params, "type", DT_COLORSPACE_STANDARD_MATRIX)
       || !set_int(info, get_param, get_field, params, "type_work", DT_COLORSPACE_LIN_REC2020)
       || !set_int(info, get_param, get_field, params, "normalize", 0) /* source DT_NORMALIZE_OFF */
       || !set_int(info, get_param, get_field, params, "blue_mapping", 0)
       || !set_int(info, get_param, get_field, params, "nikon_scene", 1)) return 9;
  }
  for(int i = 0; i < set_count; i++)
    if(!patch_spec(info, get_param, get_field, params, sets[i])) return 10;

  FILE *output = _wfopen(output_path, L"wb");
  if(!output) { fprintf(stderr, "cannot open output parameter blob\n"); return 11; }
  const int write_failed = fwrite(params, 1, info->size, output) != info->size;
  const int close_failed = fclose(output) != 0;
  if(write_failed || close_failed)
  { fprintf(stderr, "cannot write output parameter blob\n"); return 11; }
  printf("{\"api_version\":%d,\"params_version\":%d,\"type_name\":\"%s\",\"size\":%zu,\"output\":\"written\"}\n",
         info->api_version, info->params_version, info->type_name ? info->type_name : "",
         info->size);
  free(params);
  FreeLibrary(module);
  return 0;
}
