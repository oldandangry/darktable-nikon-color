/* Test-only DLL for windows_cli_launcher.c. It redirects two functions of the
   core library, in this process's memory only. Neither touches a pixel.

   - dt_write_ppm, which darktable 5.8.0 uses for --dump-pipe. It stores 16-bit
     integers clipped to 0..1, which loses the values the comparison needs.
     darktable's earlier writer, dt_write_pfm, is still in the core library with
     the same arguments and stores the pipe's float32 values unchanged. It gets
     colorin's CPU input and output, with the extension .pfm; no other dump is
     written.
   - With NIKON_CLI_FORCE_TILES set, default_tiling_callback, which colorin uses.
     It reports a memory factor of 2, and darktable never tiles below 2.2. The
     replacement gives colorin a factor of 3, as capture_host.c does on Linux,
     and every other module the function's own result. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>

#include "develop/imageop.h"
#include "develop/tiling.h"

// libintl.h, which darktable includes, renames it to a function of a library not linked here
#undef snprintf

typedef void (*writer_t)(const char *, size_t, size_t, const void *, size_t);
static writer_t write_pfm;

static void write_colorin(const char *filename, const size_t width, const size_t height,
                          const void *data, const size_t bpp)
{
  const char *dot = filename ? strrchr(filename, '.') : NULL;
  char path[4096];
  if(!dot || (!strstr(filename, "_colorin_cpu_in.") && !strstr(filename, "_colorin_cpu_out."))) return;
  const int length = snprintf(path, sizeof(path), "%.*s.pfm", (int)(dot - filename), filename);
  if(length > 0 && (size_t)length < sizeof(path)) write_pfm(path, width, height, data, bpp);
}

static void tile_colorin(dt_iop_module_t *self, dt_dev_pixelpipe_iop_t *piece, const dt_iop_roi_t *roi_in,
                         const dt_iop_roi_t *roi_out, dt_develop_tiling_t *tiling)
{
  (void)piece;
  const float ratio = ((float)roi_out->width * (float)roi_out->height)
                      / ((float)roi_in->width * (float)roi_in->height);
  tiling->factor = tiling->factor_cl = strcmp(self->op, "colorin") ? 1.0f + ratio : 3.0f;
  tiling->maxbuf = tiling->maxbuf_cl = 1.0f;
  tiling->overhead = 0;
  tiling->overlap = (self->flags() & IOP_FLAGS_TILING_FULL_ROI) == IOP_FLAGS_TILING_FULL_ROI ? 4 : 0;
  tiling->align = 1;
}

static BOOL redirect(const HMODULE core, const char *name, const void *target)
{
  unsigned char *function = (unsigned char *)GetProcAddress(core, name);
  unsigned char jump[14] = { 0xff, 0x25, 0, 0, 0, 0 };  // jmp [rip+0], then the 64-bit target
  DWORD protection;
  if(!function || !VirtualProtect(function, sizeof(jump), PAGE_EXECUTE_READWRITE, &protection)) return FALSE;
  memcpy(jump + 6, &target, sizeof(target));
  memcpy(function, jump, sizeof(jump));
  VirtualProtect(function, sizeof(jump), protection, &protection);
  return FlushInstructionCache(GetCurrentProcess(), function, sizeof(jump));
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, LPVOID reserved)
{
  (void)self;
  (void)reserved;
  if(reason != DLL_PROCESS_ATTACH) return TRUE;
  const HMODULE core = GetModuleHandleW(L"libdarktable.dll");
  write_pfm = core ? (writer_t)(void *)GetProcAddress(core, "dt_write_pfm") : NULL;
  if(!write_pfm || !redirect(core, "dt_write_ppm", (void *)write_colorin)) return FALSE;
  return !GetEnvironmentVariableW(L"NIKON_CLI_FORCE_TILES", NULL, 0)
         || redirect(core, "default_tiling_callback", (void *)tile_colorin);
}
