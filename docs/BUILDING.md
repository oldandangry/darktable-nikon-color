# Building

The module is not a plug-in that can be added to any darktable. It comes as a changed darktable 5.8.0: a few files of the program are replaced, and the module and the core library are built together.

| You want | Go to |
| --- | --- |
| to use it on Linux | [Linux](#linux) |
| to try it on a Mac | [macOS](#macos) |
| to run the tests, or work on the code | [A pair for testing](#a-pair-for-testing) |
| to build the Windows files | [Windows](#windows) |
| to check that a release was built from this source | [Check a release](#check-a-release) |

You need Git and Python 3 (3.12 and 3.13 were used). All commands run from the folder that holds `src/` and `tools/`. Builds and downloads go into `.local/` there, unless you set `NIKON_COLOR_WORK` to another folder.

## Get the source

darktable's source, at exactly the version this module was made for:

```bash
git clone --branch release-5.8.0 --depth 1 https://github.com/darktable-org/darktable.git .local/upstream
git -C .local/upstream submodule update --init --depth 1 -- src/external/LibRaw src/external/OpenCL \
  src/external/libxcf src/external/lua-scripts src/external/rawspeed src/external/whereami
```

Then add the module:

```bash
python3 tools/prepare.py --source .local/upstream
```

`prepare.py` checks that this is the right commit with the right submodules, applies the patch and copies five files into it. Running it twice does no harm. It refuses a checkout with other changes.

On Windows, do this in WSL. Windows' own Git may change the line endings, and `prepare.py` then refuses the files.

## Linux

This gives you a complete darktable with the Nikon option.

**1. Install what darktable needs.** Its [README](https://github.com/darktable-org/darktable/blob/release-5.8.0/README.md#dependencies) lists it for each distribution. Your distribution's package of darktable may be older than 5.8.0, so one or two libraries can be missing after that. libarchive's development files (`libarchive-dev`) are new in 5.8.0.

**2. Build and install** into a folder of your own:

```bash
cmake -S .local/upstream -B .local/build/darktable -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$HOME/darktable-nikon"
cmake --build .local/build/darktable
cmake --install .local/build/darktable
```

If CMake stops because an optional library is missing, install its development package or switch the feature off. For example, `-DUSE_GMIC=OFF -DUSE_LUA=OFF` builds without compressed LUTs and without Lua scripts.

**3. Start it:**

```bash
"$HOME/darktable-nikon/bin/darktable"
```

The theme of the Windows package is not installed by this. To add it, copy it and choose *grey-orange* in *preferences → general → theme*:

```bash
cp package/themes/grey-orange.css "$HOME/darktable-nikon/share/darktable/themes/"
```

The build uses its own settings folder, `~/.config/darktable-nikon`, and can run beside your other darktable. Its version is shown as `5.8.0+nikon.1`: darktable 5.8.0, with release 1 of this module.

To remove it, delete `~/darktable-nikon`. Your edits are in the settings folder.

## macOS

> **Not tried with photos.** It builds and starts on Apple Silicon with macOS 15, and the module's own checks pass there. Nobody has opened a NEF or used the darkroom yet. darktable 5.8 does not support Intel Macs.

**1. Install the tools:** Apple's Xcode (26.3 was used) and [Homebrew](https://brew.sh/). Then [get the source](#get-the-source).

**2. Install what darktable needs,** from its own list:

```bash
brew bundle --file .local/upstream/.ci/Brewfile
```

**3. Build, install and start it** with the same commands as on [Linux](#linux).

darktable has [instructions of its own](https://github.com/darktable-org/darktable/blob/release-5.8.0/packaging/macosx/BUILD_hb.txt) for turning a build into an app. We have not tried them with this module. If you do, leave out `--configdir` and `--cachedir` when you start it, because they point to the folders of an ordinary darktable.

[`macos.yml`](../.github/workflows/macos.yml) does the same on one of GitHub's Macs: it builds darktable, starts it, exports a small test picture and runs the compact checks. It is started by hand, under *Actions → macOS*.

## A pair for testing

The [tests](../tests/README.md) compare this build with an unmodified darktable that was built in the same way. They need two things:

**The pair:** the module and the core library, built with fixed options into an empty folder:

```bash
python3 tools/build.py --source .local/upstream --build .local/build/linux --stage .local/stage/linux \
  --toolchain linux --opencl off --jobs 8
```

**A stock host:** the same darktable source without the module, built and installed with the same options. Make a second clone and don't run `prepare.py` on it:

```bash
cmake -S .local/upstream-stock -B .local/build/linux-stock -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DUSE_OPENCL=OFF -DUSE_LUA=OFF -DUSE_GMIC=OFF -DUSE_IMAGEMAGICK=OFF -DBUILD_PRINT=OFF \
  -DBUILD_TESTING=OFF -DBUILD_DOCS=OFF
cmake --build .local/build/linux-stock
cmake --install .local/build/linux-stock --prefix .local/host/linux-stock
```

Then copy the stock host, and replace two files in the copy with those from the stage: `lib/darktable/libdarktable.so` and `lib/darktable/plugins/libcolorin.so`. The copy is the `<host>` of the tests.

When a program starts from that copy, it may print that *darktable_package_version has different size*. That is harmless.

## Windows

The Windows release is darktable's official package with two files replaced. They have to fit the other files exactly, so they are built with the same compiler packages and libraries as the official ones.

These steps were done on Windows 11, with the scripts running in WSL and the compiler on Windows. Use paths without spaces.

**1. The compiler.** Install [MSYS2](https://www.msys2.org/) in a folder of its own, by default `.local/toolchain/msys64-5.8.0`. Its UCRT64 packages must have exactly the versions listed under `toolchain` in [`tools/windows-sdk.lock.json`](../tools/windows-sdk.lock.json). MSYS2 keeps old packages on its servers; download those files and install them with `pacman -U`. `build.py` compares the versions and stops if one differs.

**2. The libraries' development files:**

```bash
python3 tools/prepare_windows_sdk.py
```

This downloads the locked packages, checks their hashes and puts them into `.local/sdk/prefix-5.8.0`. It does not touch the MSYS2 installation. Under WSL it takes over ten minutes; Windows' own Python needs two.

**3. Build:**

```bash
python3 tools/build.py --source .local/upstream --build .local/build/windows --stage .local/stage/windows \
  --toolchain msys2 --msys2-root .local/toolchain/msys64-5.8.0 --sdk-prefix .local/sdk/prefix-5.8.0 \
  --opencl on --jobs 8
```

If compiler paths such as `/ucrt64/...` are not found, check that the variable `MSYS_NO_PATHCONV` is not set.

**4. The official package.** Download `darktable-5.8.0-win64.exe` from [darktable's release page](https://github.com/darktable-org/darktable/releases/tag/release-5.8.0) and unpack it without installing it:

```bash
python3 tools/unpack_inno.py darktable-5.8.0-win64.exe .local/host/official-5.8.0
```

The installer itself would register darktable for your whole account, and offer to remove one that is already there.

**5. Put them together.** Copy the unpacked folder, and replace `bin/libdarktable.dll` and `lib/darktable/plugins/libcolorin.dll` in the copy with the files from the stage. Never replace them in a darktable you use. `tools/install.ps1` does the same with more checks, for the exact pair listed in [`hosts/`](../hosts/).

**6. The package.** This makes the zip of the release, and the archive with its source:

```bash
python3 tools/package.py build --official .local/host/official-5.8.0 --stage .local/stage/windows
python3 tools/package.py source --source .local/upstream
```

`build` accepts only the exact files listed in `hosts/`. For a build of your own with other changes, stop after step 5.

## Check a release

A Windows build does not depend on where or when it was made. Local paths and the time are kept out of it. With the locked compiler and libraries you get **the same two files, byte for byte**, as in the release.

1. Build as above.
2. Compare the SHA-256 of your two files with those under `files` in [`hosts/windows-5.8.0/evidence/PACKAGE_MANIFEST.json`](../hosts/windows-5.8.0/evidence/PACKAGE_MANIFEST.json):

   ```powershell
   Get-FileHash .local\stage\windows\bin\libdarktable.dll, .local\stage\windows\lib\darktable\plugins\libcolorin.dll
   ```

3. Check every file of the downloaded package. Use this repository as it was at the release (`git checkout 5.8.0-nikon.1`), because texts that are also in the package may have changed since:

   ```bash
   python3 tools/package.py check darktable-5.8.0-nikon.1-win64.zip
   ```

   It compares them with [`hosts/windows-5.8.0/QUALIFIED_HOST.json`](../hosts/windows-5.8.0/QUALIFIED_HOST.json), which has the SHA-256 of every official file and of the two changed ones, and with the additions in this repository. You can check that record itself against the installer you unpacked.

Linux builds are not reproducible in this way.
