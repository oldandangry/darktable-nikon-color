# The colour pipeline

This page explains what the Nikon option does to colour, why it is built that way, and what follows from it. It is written for people who know colour science or image processing. Every rule and rounding is in [the colour specification](COLOR_SPECIFICATION.md), and [Validation](VALIDATION.md) says how well each part is supported.

- [In short](#in-short)
- [Where this comes from](#where-this-comes-from)
- [Why one matrix is not enough](#why-one-matrix-is-not-enough)
- [The steps](#the-steps)
- [What it does to real colours](#what-it-does-to-real-colours)
- [Properties, and what follows from them](#properties-and-what-follows-from-them)
- [Where it sits in darktable](#where-it-sits-in-darktable)
- [What it keeps from Nikon and what it leaves out](#what-it-keeps-from-nikon-and-what-it-leaves-out)
- [Related methods](#related-methods)
- [What we don't know](#what-we-dont-know)

## In short

darktable turns camera RGB into colour with one 3×3 matrix for each camera model, applied to linear light. NX Studio, Nikon's raw developer, also has one main matrix for each model, but it treats colour differently in three ways:

1. **The main matrix acts on gamma-encoded values.** Near grey this makes almost no difference. The more saturated a colour is, the more it matters.
2. **A smaller correction depends on the hue.** White balance decides its strength: slight in most daylight, stronger in warm light.
3. **The camera body adds its own matrix,** a fine adjustment that the camera stores in every NEF.

The Nikon option does the same in a form that scales exactly with exposure, as scene-referred editing needs:

```text
rgb = R · decode( T · K(hue) · L · encode( P · M · camera RGB ) )
```

`M` is the body matrix, `L` and `T` together are the main matrix, and `K` is the hue-dependent correction. `P` and `R` change the RGB space, and *encode* and *decode* are the powers 1/2.2 and 2.2.

## Where this comes from

Nikon does not document its colour processing, and we had no access to internal documents. What is described here was worked out by reverse engineering, from two sources:

- **NX Studio 1.11.0.** All colour data in the module come from it, and it is what the module was compared with.
- **The firmware of the Z 7II.** We disassembled it and read the parts that deal with colour. The camera stores the body matrix, combines it with the same input conversion `P` as NX Studio, and holds the same matrix `L` and the same hue data, from which `K` is made. What its image processor then does with them we did not establish. In places we compared it with the firmware of the Z 7 and the Z 6II. The Z 7's holds the same `L` and hue data as the Z 7II's. We changed nothing in any camera.

So the module follows NX Studio. That a camera makes its own JPEGs in the same way is plausible, but not shown.

We publish the results, but not the disassembly or the technical details of the firmware. Our understanding of the firmware has not been thoroughly validated, and misunderstandings about how it works could have consequences. We also want to stay clear of the legal questions that sharing such details could raise. No firmware and no Nikon program code is included here.

The research, code and documentation were created with extensive help from AI assistants, under the direction of the project's author. Judge the result by [the checks](VALIDATION.md), many of which you can repeat. Some of it may be wrong, and [corrections](../README.md#reporting-a-problem) are welcome.

## Why one matrix is not enough

A colorimetric camera would need spectral sensitivities that are a linear combination of the eye's (the Luther condition). Real sensors don't have them. Two surfaces that look alike can then give different camera RGB, and surfaces that look different can give the same. No processing repairs that completely.

A 3×3 matrix is the simplest compromise. It is additive, so it treats mixtures of light correctly, and it scales with exposure. But it has only six free numbers once white is fixed. Fitted well to skin tones and foliage, it may miss some blues, and the other way round.

More accurate or more pleasing colours need something more flexible, and the price is usually additivity. For scene-referred work one property has to stay: the colour of a surface must not change with exposure. The Nikon option gives up additivity and keeps this one.

## The steps

### The body matrix

Each camera body stores a matrix of its own, `M`. It is close to identity and its rows sum to one, so it leaves greys alone. It differs between two bodies of the same model, which suggests that it evens out differences between sensors. Its effect is small: about 0.2 ΔE00 on a colour chart.

### The input space

NX Studio then multiplies by `P`, the standard matrix from linear sRGB to Adobe RGB (1998). In other words, it treats camera RGB *as if* it were linear sRGB. It is not. This is bookkeeping, and the real characterization of the camera follows in the next step.

### The main matrix

The values are raised to the power 256/563, about 1/2.2. That is the exact inverse of Adobe RGB (1998)'s gamma, 563/256 = 2.19921875. Then come `L` and `T`:

- `L` turns the three channels into one luma-like sum and two colour differences, `z1` and `z2`. These are the two *opponent* coordinates.
- `T` turns them back into RGB. It equals the BT.601 matrix from YCbCr to RGB to within 0.0014.

This looks like a change of axes and back, but `T` does not undo `L`. Their product, for the Z7 group, is:

```text
T · L =  1.69  −0.71   0.01
        −0.24   1.61  −0.37
         0.16  −1.12   1.95
```

It has the form of an ordinary camera matrix. Its rows sum to one, so greys stay grey. The large diagonal and the negative values beside it separate the channels, and that raises saturation. **This is Nikon's counterpart of darktable's camera matrix, and it does nearly all of the work.** What is unusual is that it acts on encoded values.

- **Near grey,** the power and its inverse cancel to first order. The operation then behaves like the same matrix in linear light.
- **In saturated colours,** the weakest channel counts for more. A channel at 5 % of the strongest becomes 26 % after encoding. In linear light this matrix would drive the weakest channel of a strong yellow far below zero. On the test chart's yellow patch it would give a chroma of 207. On encoded values the result is 80, which is also the chart's published value.

So the encoding lets one strong matrix separate muted colours clearly without throwing saturated ones out of range.

![Line chart: the difference between the operation and the same matrix in linear light grows from zero at grey to 2 ΔE00 for the blue patch, 4 for the green one and 6 for the red one](images/away-from-grey.svg)

### The hue step

Between `L` and `T`, the matrix `K` adjusts the two opponent coordinates. The plane they span is divided into 32 sectors. Each has its own small matrix, and in between they are interpolated. `K` can make a colour stronger or weaker, turn its hue, and change its brightness a little. A pixel without colour passes unchanged.

![Two line charts over the angle in the opponent plane, for blend levels 0, 3 and 6. At level 0 colours change by up to 5 % and 2 degrees, at level 6 by up to 14 % and 7 degrees](images/hue-step.svg)

"Hue" here is the ratio of `z1` to `z2` in the encoded space. It is not CIELAB hue, and the 32 sectors are not equal steps for the eye.

### The blend level

NX Studio keeps two sets of coefficients for `K`, and the *blend level* says how they are mixed. At level 0 only the first set counts. Each level adds about a tenth of the second set, up to level 6, or 10 for the Z 5.

- **White balance** chooses the level through a map that all cameras share. Gains for daylight give 0 or 1, gains for warm light give more.
- **With automatic white balance, a number the camera stored with the shot can raise it.** It did in 13 of the 16 such photos we recorded. Nine of these had daylight-like gains, for which the map alone gives 0. They ended at levels from 0 to 5. In our Z 7II files the number is lower for darker scenes. What the camera measures is not known.

![Map of the blend level over the red and blue gain. Daylight gains lie in the area of level 0; the level rises towards warm light at the upper left and towards high gains](images/blend-level.svg)

This resembles a DNG profile with two illuminants, which mixes two sets of data by colour temperature. But the level is not a colour temperature, and it is not established that Nikon's two sets were made for two lights.

### White and the output

White balance makes the scene's white equal in all three channels, and equal channels become the white of the output, D65. The result is therefore not the colorimetry of the scene. It describes colours as if the scene had been adapted to D65, by simple scaling of the camera's channels. This is also why *color calibration* must not adapt to the light a second time.

`R` converts to linear Rec.2020, darktable's working space. This last matrix is ours.

## What it does to real colours

The size of each step, for the 18 coloured patches of a ColorChecker taken with a Z 7II. The figures are averages in ΔE00, with the largest in brackets:

| Step | Daylight, level 0 | Low light, level 5 |
| --- | ---: | ---: |
| Main matrix, `L` and `T` | 9.1 (12.8) | 9.4 (12.9) |
| Hue step, `K` | 0.4 (0.7) | 1.8 (4.8) |
| Body matrix, `M` | 0.2 (0.2) | 0.2 (0.2) |

The main matrix about doubles the chroma compared with camera RGB read as sRGB. The hue step is a correction on top, and in daylight it is hardly visible.

![Two charts of the chart's patches in the a*b* plane. Left: the operation moves all colours outwards. Right: compared with darktable's matrix the module's colours are more saturated, and blues turn towards violet](images/chart-colours.svg)

**Could a matrix do the same?** Not quite. We fitted the best single 3×3 to these results, for one light at a time. It still leaves 2.1 ΔE00 on average in daylight and 2.0 in low light, 3.7 at most. On 452 patches of a [published study](VALIDATION.md#against-measured-colours) it leaves 2.0 to 2.4 on average and up to 12.

[`tests/describe_operation.py`](../tests/describe_operation.py) calculates these figures and draws the plots. Only the last sentence rests on data that are not included here.

## Properties, and what follows from them

**It scales with exposure.** Doubling the input doubles the output. A common factor passes through a power as a common factor. `L` and `T` are linear, `K` depends only on the ratio of two coordinates, and the last power turns the factor back into itself. This matters in darktable, because *exposure* comes before this step. Otherwise every move of the exposure slider would change the colours.

**It is not additive.** The result for a mixture of two lights is not the sum of the two results ([example](COLOR_SPECIFICATION.md#a-worked-example)). In practice:

- *Noise becomes a colour shift.* Average a noisy grey after a matrix, and you get grey. After this operation you get slightly too much blue: about 0.4 ΔE00 at a signal-to-noise ratio of 10, 1.3 at 5 and 3.2 at 3, once lifted to mid-grey. So reduce noise before this step. *Denoise (profiled)* comes before it by default.
- *Scaling and colour do not commute.* Fine coloured detail can look slightly different in a small export than in a full-size one.

**It goes beyond the output's gamut.** If only the blue channel responds, as with a deep blue LED, Rec.2020 blue becomes 4.25 times that response and green −0.16 times. Nothing is clipped here, so such colours may need gamut compression later.

**It can be undone.** For every camera group and every blend level the hue step is one-to-one. This was proved with exact fractions, not only tried on samples. The other steps can be undone as well, so no two camera colours collapse into one.

**It is continuous, but not perfectly smooth.** At the borders of the 32 sectors the slope changes.

**Greys** stay exactly grey in half of the camera groups, and to within a few thousandths in the others ([figures](COLOR_SPECIFICATION.md#greys)).

## Where it sits in darktable

```mermaid
flowchart LR
  A["raw data,<br/>white balance"] --> B["demosaic,<br/>denoise (profiled)"] --> C["exposure,<br/>tone equalizer"] --> D["input color profile<br/><b>Nikon scene-linear color</b>"] --> E["color balance and<br/>other grading"] --> F[tone mapping] --> G[output profile]
  N["NEF: body matrix,<br/>as-shot white balance"] --> D
```

This is darktable 5.8.0's default order for raw files.

- **Input:** camera RGB after darktable's own raw preparation, white balance and demosaic, as floating-point values.
- **Output:** linear Rec.2020 with a D65 white point. Values may be negative or above one.
- **Replaced:** darktable's camera matrix and its late white-balance correction. Both are skipped.
- **Unchanged:** everything before and after. With the option off, the module runs darktable's own code.

White balance is applied by darktable's *white balance* module and nowhere else. The Nikon option only looks at the gains to choose the blend level. [The contract](../CONTRACT.md) covers the rest: saved edits, activation and errors.

## What it keeps from Nikon and what it leaves out

NX Studio does not have this operation as a separate step. There, the model's colour is built into the rendering of a Picture Control, together with its tone curve and saturation. The module takes the part that all Picture Controls share.

**Kept:** the body matrix, `P`, `L`, `T`, both sets of hue coefficients, their mixing, and the choice of the blend level.

**Ours:** the pure power in the encoding, and the output matrix. NX Studio decodes with the power 563/256, but encodes with a curve of its own. Over four stops in the middle of the range, the two undo each other to within about 0.2 %. The module uses the exact inverse everywhere, and that is what makes it scale with exposure.

**Left out:**

- **The Picture Control's** tone curve, contrast, saturation and hue settings.
- **Nikon's behaviour near black and near white.** On a Z 7II at ISO 100 the four stops lie about 1.8 to 5.8 stops below the point where green clips. Above them Nikon's curve bends, in each channel by itself. It falls to 0.95 of a straight line one stop below clipping and to 0.71 at clipping. Bright, saturated colours therefore turn paler and shift in hue in NX Studio, and not here. In darktable, highlights are the tone mapper's job.
- **Less saturation at high ISO.** NX Studio reduces the saturation of near-neutral colours at higher ISO values. On the Z 7II the largest effect is below 0.5 ΔE00 up to ISO 1250, below 1.7 up to ISO 5000, and between 3 and 9 from ISO 6400. In darktable, that is a job for denoising.
- **Gamut mapping and clipping.**
- **Everything NX Studio does before colour,** such as demosaicing and lens corrections. darktable does its own.

NX Studio can also calculate in two variants, one built on sRGB and one on Adobe RGB. The module follows the second. [Validation](VALIDATION.md#against-nx-studio) says how far apart they are.

## Related methods

The parts are not new to colour science:

- **Hue-dependent matrices that keep exposure.** [Andersen and Hardeberg](https://library.imaging.org/cic/articles/13/1/art00028) give each range of hues its own matrix, in linear camera RGB. [Mackiewicz, Andersen and Finlayson](https://ueaeprints.uea.ac.uk/id/eprint/57104) extend this. Nikon's hue step is similar, but works on encoded values, on top of a common matrix.
- **Root-polynomial correction.** [Finlayson, Mackiewicz and Hurlbert](https://ueaeprints.uea.ac.uk/id/eprint/52673/) add terms such as √(RG) to the matrix. These, too, are non-additive and scale with exposure.
- **DCP profiles** can add tables that shift hue and change saturation after the matrix, for two illuminants.

Methods like these could probably come close to this operation. A single matrix can't.

## What we don't know

- Whether the camera itself makes its JPEGs with this calculation.
- How Nikon determines the body matrix, and against what target.
- Whether the hue coefficients correct measured errors or express a taste.
- What the camera's stored number measures that can raise the blend level.
- Which of its two variants the NX Studio application uses for a given file.
