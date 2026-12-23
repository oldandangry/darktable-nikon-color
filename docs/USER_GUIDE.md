# User guide

This guide covers what is different from a standard darktable. For everything else, use the [darktable manual](https://docs.darktable.org/usermanual/stable/en/).

- [Install and start](#install-and-start)
- [Turn it on](#turn-it-on)
- [High ISO and dark photos](#high-iso-and-dark-photos)
- [White balance](#white-balance)
- [Color calibration](#color-calibration)
- [Copying an edit to other photos](#copying-an-edit-to-other-photos)
- [Turning it off](#turning-it-off)
- [Beside a standard darktable](#beside-a-standard-darktable)
- [Cameras and files](#cameras-and-files)
- [Messages and what to do](#messages-and-what-to-do)
- [Questions](#questions)

## Install and start

**Windows.** Unpack the whole zip into a folder of its own and double-click `darktable-nikon.cmd` in it. There is no installer, and a darktable you already have stays as it is.

The programs are not signed; neither is darktable's own installer. Windows may therefore warn before the first start. If you downloaded the zip from [the release page](https://github.com/oldandangry/darktable-nikon-color/releases/latest), choose *More info* and then *Run anyway*.

For a newer release, unpack it into a new folder. It uses the same settings folder, so your edits are there.

To remove it, delete that folder and the settings folder ([where it is](#beside-a-standard-darktable)). The settings folder holds the library with your edits, so keep it if you may want them again.

**Linux and macOS.** Build it as described in [Building](BUILDING.md). On macOS nobody has used it with photos yet.

**Another look.** The Windows package adds a theme to darktable's own: *grey-orange*, dark neutral grey with orange accents. Choose it in *preferences → general → theme*. It changes only darktable's appearance, not your photos. On Linux, first copy [`package/themes/grey-orange.css`](../package/themes/grey-orange.css) into `share/darktable/themes/` of the installed darktable.

## Turn it on

1. Open a NEF in the darkroom.
2. Go to the *input color profile* module. If you don't see it, type its name into the module search box.
3. Turn on **Nikon scene-linear color**.

This prepares the edit as well as switching the colours:

- *white balance* is set to **as shot**;
- *color calibration* is turned off if all it did was adapt to the light, which is what it does in a new edit. If you had also graded in it, the grading stays and only the adaptation goes;
- the input and working profiles are fixed, and their menus are greyed out.

One undo (Ctrl+Z) takes all of it back.

After that, edit as usual. Your tone mapper (sigmoid, AgX or filmic) still decides brightness, contrast and how highlights roll off. If you had already set saturation or color balance to your taste, you may want a little less of it now.

**New photos.** The checkbox is off by default. You turn it on for each photo, or [copy it from another](#copying-an-edit-to-other-photos).

## High ISO and dark photos

Reduce noise with *denoise (profiled)*. It works before the Nikon step, and that matters more here than in a standard edit: Nikon's colour model turns strong noise into a slight colour shift, towards blue in dark greys. A module that removes noise later cannot undo that ([why](COLOR_PIPELINE.md#properties-and-what-follows-from-them)).

## White balance

Set white balance in the *white balance* module, not in color calibration. Its picker, sliders and camera presets all work.

Nikon's colour model depends on white balance too, so changing it can also change how colours are adjusted. That happens by itself.

- **As shot** uses the camera's own setting. If the camera was on automatic white balance, the module also uses what the camera noted about that shot, as Nikon's software does.
- **Camera reference** is a fixed daylight setting (D65), not the light of your scene. In a standard edit color calibration corrects it later. Here nothing does, so use *as shot* or your own white balance.
- **Prepare data for color calibration** should stay off. Nothing uses the prepared data here.

On a Z 8, Z 9, Z6III, Z f, Z5 II, Z5IIC or Z50 II, the colour model works from the white balance the camera recorded, even if you choose another. Nikon's software does the same. Your own white balance still applies to the picture as usual.

## Color calibration

You can still grade with *color calibration*, for example with its channel mixer. If you turn it on yourself, first set its illuminant to **same as pipeline (D50)**. Any other illuminant corrects the light a second time, after white balance has already done it, and darktable then warns that white balance is applied twice.

If color calibration detects the light from the picture, Nikon cannot be turned on until you choose another illuminant. A message says so, and nothing changes.

## Copying an edit to other photos

Three modules belong together: *input color profile*, *white balance* and *color calibration*.

- **Copying the whole history** takes all three.
- **Copying selected modules, or making a style:** include all three, also color calibration when it is turned off. Otherwise a photo whose color calibration is still on gets its light corrected twice, and its colours are wrong.

*As shot* white balance means each photo's own. You can copy it between photos taken in different light.

Copy it only to photos from supported cameras. On any other, the module shows an error and the photo cannot be exported until you turn Nikon off.

## Turning it off

Clear the checkbox. That switches only the colours back to darktable's; white balance and color calibration stay as they are. To get your earlier settings back as well, use undo or select an earlier step in the history.

## Beside a standard darktable

This build and a standard darktable can be installed together, and can run at the same time.

| | Standard darktable | This build |
| --- | --- | --- |
| Settings, library, presets, styles | `darktable` folder | `darktable-nikon` folder |
| Sidecar files (`.xmp`) | written by default | **off** in a new profile |

On Windows the settings folder is `%LOCALAPPDATA%\darktable-nikon` (paste that into Explorer's address bar); on Linux and macOS it is `~/.config/darktable-nikon`.

**Why sidecar files are off.** darktable can save an edit in an `.xmp` file beside the photo. A standard darktable would read this build's files but not understand the Nikon setting, and would show the photo in other colours. If only this build uses your photo folder, you can turn them on in *preferences → storage*. The window that welcomes you on the first start asks about it too (*create XMP files*); otherwise leave it at *never* there.

**While they are off, your edits exist only in this build's library.** Back up the settings folder.

On Windows both write their messages to the same text file, `Documents\Darktable\darktable-log.txt`.

- **From standard darktable to this build:** your existing `.xmp` files open here as they are, with Nikon off.
- **The other way round:** a standard darktable 5.8 opens the edit but sets *input color profile* to its defaults. The rest of the edit is kept, white balance and a turned-off color calibration among it, so the photo will not look right without further work.

## Cameras and files

| Camera | Tested | Remarks |
| --- | --- | --- |
| Z 7II | 7 files | |
| Z 6II, Z 5, Z 50, D780 | 1 file each | |
| Z 8 | 6 files, 4 cameras | high-efficiency files not tried |
| Z 9 | 3 files, 2 cameras | high-efficiency files not tried |
| Z f | 5 files, 2 cameras | high-efficiency files included |
| Z5 II | 2 files | |
| Z6III | 2 files | both high-efficiency |
| Z 6, Z 7, Z 30, Z fc | none | same colour data as a tested camera |
| Z50 II | 2 files, outside darktable only | darktable 5.8.0 does not open its high-efficiency files. Its lossless compressed files should work, but none was tried |
| Z5IIC | 2 files, outside darktable only | darktable 5.8.0 does not open its files |

Use the camera's original NEF. A DNG, TIFF or JPEG made from it will not work, because the module needs data that only the NEF holds. A NEF that other software has rewritten may not work either.

## Messages and what to do

| Message | Meaning | What to do |
| --- | --- | --- |
| *Nikon calibration or white balance is unavailable* | The camera is not supported, or the file lacks the data the module needs. Nothing was changed. | Check the camera list. Use the original NEF. |
| *Nikon as-shot white balance is unsupported* | darktable and the NEF do not agree on the white balance at capture, or it cannot be used. Nothing was changed. | Please report it, with the camera model. |
| *Nikon scene-linear color: choose an illuminant in color calibration, not detection* | Color calibration is set to detect the light. Nothing was changed. | Choose another illuminant in color calibration, or turn it off, and try again. |
| *Nikon scene-linear color: color calibration has an unknown illuminant or adaptation* | The edit has a color calibration setting this version does not know. Nothing was changed. | Reset color calibration and try again. |
| *Nikon scene processing failed* (on the module) | The picture could not be calculated. darktable keeps the last good one, and an export stops without writing a file. | See below. |

*Nikon scene processing failed* has a few usual causes:

- the edit was copied to a photo from a camera that is not supported: turn Nikon off for it;
- a style or preset set the module to another input or working profile: turn Nikon off and on again, which puts them right;
- the original NEF has been moved or its drive is not connected, and darktable has no *local copy* of the photo: bring the file back, then reopen the photo.

The module stops on purpose in these cases. Otherwise you could export wrong colours without noticing.

## Questions

**Is this what my camera's JPEG looks like?** No. It follows NX Studio, and leaves out the Picture Control. A JPEG has a Picture Control, with its own contrast and saturation. This gives you the colour underneath, ready for your own edit.

**Should I also use a DCP or ICC profile, or a LUT that imitates Nikon?** No. They are made for darktable's or Adobe's starting colours and would change the colours twice.

**Is it slower?** The Nikon step runs on the processor, not the graphics card. In an earlier version it took about 0.4 seconds for a 45-megapixel picture on a desktop computer (Intel i5-14600K, eight threads). Other modules still use the graphics card.

**Does it change my NEFs?** No. darktable leaves raw files alone, and so does this module. It only reads them.

**Will it stay with darktable 5.8.0?** This release does. Each darktable version needs its own build of the module, so please don't copy its files into another one.
