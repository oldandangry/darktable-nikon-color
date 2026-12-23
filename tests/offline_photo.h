/* Included by the two Linux LD_PRELOAD libraries, capture_host.c and gui_actor.c. */
#include "common/image.h"
#include <glib/gstdio.h>
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

/* Test-only override: take the photo offline once darktable has opened it,
 * which needs the original. With NIKON_HOST_OFFLINE=copy darktable first makes
 * its own local copy, with any other value there is none. */
dt_imgid_t dt_image_import(const dt_filmid_t film_id, const char *filename,
                           const gboolean override_ignore_nonraws, const gboolean raise_signals)
{
  typedef dt_imgid_t (*import_fn)(dt_filmid_t, const char *, gboolean, gboolean);
  static import_fn real_import;
  if(!real_import) real_import = (import_fn)dlsym(RTLD_NEXT, "dt_image_import");
  if(!real_import) abort();
  const dt_imgid_t id = real_import(film_id, filename, override_ignore_nonraws, raise_signals);
  const char *offline = getenv("NIKON_HOST_OFFLINE");
  if(offline && dt_is_valid_imgid(id))
  {
    if(!strcmp(offline, "copy") && dt_image_local_copy_set(id)) abort();
    char *moved = g_strconcat(filename, ".offline", NULL);
    if(g_rename(filename, moved)) abort();
    g_free(moved);
  }
  return id;
}
