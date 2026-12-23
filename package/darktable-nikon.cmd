@echo off
rem Starts the darktable in this folder. Its settings and library are in
rem %LOCALAPPDATA%\darktable-nikon, apart from those of any other darktable.
setlocal
if not exist "%~dp0bin\darktable.exe" goto incomplete
rem Lua modules set up for other programs may be of another Lua version.
set "LUA_PATH="
set "LUA_CPATH="
start "" "%~dp0bin\darktable.exe" %*
exit /b

:incomplete
echo darktable is not beside this file.
echo Unpack the whole zip file into a folder, and start darktable-nikon.cmd there.
echo.
pause
exit /b 1
