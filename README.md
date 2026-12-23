# darktable-nikon-color

Nikon's colour in [darktable](https://www.darktable.org/), for sixteen Nikon cameras.

This is darktable 5.8.0 with one addition: a checkbox, **Nikon scene-linear color**, in the *input color profile* module. With it on, darktable turns your NEF into colour with the colour model that Nikon's NX Studio uses for your camera, instead of its own colour matrix. Everything else, from denoising and exposure to tone mapping, is darktable as you know it.

> **Unofficial.** This project is not made, checked or supported by Nikon or by the darktable project. Please don't report problems with this build to darktable.

| Nikon off | Nikon on |
| :-: | :-: |
| [![An autumn forest path with darktable's standard colour: the spruce branches are a dull green](docs/images/nikon-off.jpg)](docs/images/nikon-off.jpg) | [![The same photo with the Nikon colour: the spruce and the moss are a stronger green](docs/images/nikon-on.jpg)](docs/images/nikon-on.jpg) |

One Z 7II photo, exported twice from the same edit. Only the checkbox differs: white balance, exposure and tone mapping are the same in both, and *color calibration* is off in both. So the first picture shows darktable's matrix, not darktable's default edit. Click a picture to see it larger.

Both pictures use *sigmoid* with its gentle *smooth* preset, and the difference between them is subtle. In your own edits it can be much clearer. With other tone mappers, *AgX* in particular, Nikon on and off can differ noticeably in saturation and in how certain colours are handled.

> ☕ **Enjoying the colours?** This project took a great deal of work, and it is free for everyone. If it is useful to you and you would like to support it, you can [buy me a coffee](https://buymeacoffee.com/oldandangry). Thank you!

## What it does

A raw file doesn't hold colours. It holds how strongly the sensor's red, green and blue pixels responded, and software has to work out the colours from that. darktable does it with one 3×3 matrix for each camera model, applied to linear light. Nikon's software differs in three ways:

- **Its main matrix works on gamma-encoded values.** Greys and muted colours hardly notice, but saturated colours do. Most of the visible change comes from this matrix.
- **A smaller correction depends on the hue.** White balance sets its strength: slight in most daylight, stronger in warm light.
- **Your own camera body adds a fine adjustment,** which it stores in every NEF.

This build does the same, with NX Studio's data for your camera. The result still scales with exposure, so it fits darktable's scene-referred workflow.

**What you will see.** Colours are more saturated than with darktable's standard matrix, about a quarter more on the test chart we measured, and some hues move a little, most visibly blues. Greys keep their brightness, and contrast is still up to you.

## What it does not do

- **It is not the camera's JPEG look.** It follows NX Studio, not the camera. Picture Controls, Active D-Lighting, tone curves and NX Studio's other settings are left out on purpose. You get the colour underneath them, as a starting point for your own edit.
- **It does not promise more accurate colour.** It gives you Nikon's rendering of colour, not a measured one. In three of the four tests we made, darktable's own matrix was closer to measured colours ([details](docs/VALIDATION.md#against-measured-colours)).
- **Its edits need this build.** A standard darktable opens them without the Nikon colours.

## Cameras

| | Cameras |
| --- | --- |
| **Tested** with real files | Z 5, Z5 II, Z 6II, Z6III, Z 7II, Z 8, Z 9, Z 50, Z f, D780 |
| **Expected to work**: they share their colour data with a tested camera, but we had no file to try | Z 6, Z 7, Z 30, Z fc |
| **Limited by darktable 5.8.0** | Z50 II: darktable cannot open its high-efficiency files, and we had no other to try. Z5IIC: darktable cannot open its files yet. |

Other cameras, the ZR and Z70 among them, are not supported. The checkbox then shows a message and changes nothing, and the rest of darktable works as usual. The [user guide](docs/USER_GUIDE.md#cameras-and-files) says more about file types.

If you have a Z 6, Z 7, Z 30, Z fc or Z50 II, a report on how it works for you would help.

## Get started

**Windows** (64-bit):

1. Download `darktable-5.8.0-nikon.1-win64.zip` from [the release page](https://github.com/oldandangry/darktable-nikon-color/releases/latest) and unpack it into a folder of its own.
2. Double-click `darktable-nikon.cmd` in that folder.
3. Open a NEF in the darkroom, find *input color profile*, and turn on **Nikon scene-linear color**.

It runs beside a darktable you already have. It has its own settings and library, and changes nothing in yours.

**Linux:** there is no package. You can [build it from source](docs/BUILDING.md#linux).

**macOS:** not tried.

Then read [the user guide](docs/USER_GUIDE.md). It is short, and it explains white balance, color calibration and copying an edit to other photos.

## Where the colours come from

Nikon doesn't publish how its colour works. The colour data come from NX Studio, by reverse engineering. We also disassembled the firmware of the Z 7II and found parts of the same colour model there. In places we compared it with the firmware of the Z 7 and the Z 6II. We share the results, but not the details of the firmware: our understanding of it has not been thoroughly validated, and mistakes there could have consequences. [The colour pipeline](docs/COLOR_PIPELINE.md#where-this-comes-from) says more.

The research, code and documentation were created with extensive help from AI assistants, under the direction of the project's author. [Validation](docs/VALIDATION.md) says what was tested, what the results were and what is still open.

## Documentation

| If you want to | Read |
| --- | --- |
| use it | [User guide](docs/USER_GUIDE.md) |
| understand what it does to colour, and why | [The colour pipeline](docs/COLOR_PIPELINE.md) |
| know every rule and number of the calculation | [The colour specification](docs/COLOR_SPECIFICATION.md) |
| know how it was tested, and what was not | [Validation](docs/VALIDATION.md) |
| know exactly what the module changes in darktable | [The contract](CONTRACT.md) |
| build it | [Building](docs/BUILDING.md) |
| run the tests | [Tests](tests/README.md) |
| change the code | [Engineering rules](ENGINEERING.md) |

## Reporting a problem

Open an issue here, with the camera model, the kind of NEF, what you did and what you saw. If darktable showed a message, quote it.

**A NEF contains your camera's serial number.** Don't attach one to a public issue unless you are happy to publish that.

## Licence and credits

The code is free software under the [GNU General Public License, version 3](LICENSE) or later, like darktable itself. [NOTICE.md](NOTICE.md) lists the work of others that it builds on, and says where the colour data comes from.
