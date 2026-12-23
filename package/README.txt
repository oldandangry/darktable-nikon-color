darktable-nikon-color: Nikon's camera colour in darktable
=========================================================

This is darktable 5.8.0 with one addition: the checkbox "Nikon scene-linear
color" in the module "input color profile". It is version @VERSION@.

It is not made, checked or supported by Nikon or by the darktable project.
Please don't report problems with it to darktable.


START
-----
1. Unpack the whole zip file into a folder of its own.
2. Double-click darktable-nikon.cmd in that folder.
3. Open a NEF in the darkroom, find "input color profile", and turn on
   "Nikon scene-linear color".

On the first start darktable shows a few settings. You can close that window.
If another darktable uses the same photo folders, leave "create XMP files" at
"never"; the user guide says why.

The programs are not signed; neither is darktable's own installer. Windows may
therefore warn before the first start. If you downloaded the zip from the page
below, choose "More info" and then "Run anyway".


YOUR EDITS
----------
Settings and library are in this folder. Paste it into Explorer's address bar:

    %LOCALAPPDATA%\darktable-nikon

Sidecar files (.xmp) are off in this build, so your edits exist only in that
folder. Back it up. A darktable you already have keeps its own settings and
library, and is not changed.


REMOVE OR REPLACE
-----------------
Nothing was installed, so delete the unpacked folder. Your edits stay in the
settings folder; delete that too if you don't want them any more. For a newer
release, unpack it into a new folder. It uses the same settings folder.


READ MORE
---------
User guide:         @PAGE@/docs/USER_GUIDE.md
Supported cameras:  @PAGE@/docs/USER_GUIDE.md#cameras-and-files
Report a problem:   @REPOSITORY@/issues
Source code:        @REPOSITORY@/releases/tag/@TAG@


LICENCE
-------
GNU General Public License, version 3 or later: LICENSE.txt. NOTICE.txt says
whose work this is and what was changed. THIRD-PARTY.txt lists the libraries
that darktable uses. There is no warranty.
