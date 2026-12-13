@echo off
rem Builds a staged SkyrimLEAIChat.dll for TESV.exe 1.9.32.0 (MSVC v143+, x86).
rem Uses Skyrim LE's self-contained native_le sources so sibling ports remain isolated.
set "VSROOT="
if exist "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvarsall.bat" set "VSROOT=C:\Program Files\Microsoft Visual Studio\18\Community"
if not defined VSROOT if exist "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvarsall.bat" set "VSROOT=C:\Program Files\Microsoft Visual Studio\2022\Community"
if not defined VSROOT set "VSROOT=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools"
call "%VSROOT%\VC\Auxiliary\Build\vcvarsall.bat" x86 >nul
set "GAME=C:\BETHESDA MODDING\Steam\steamapps\common\skyrim"
set "SRC=%GAME%\src\SkyrimLEAIChat"
set "SHARED=%SRC%\native_le"
set "OUT=%SRC%\build"
if not exist "%OUT%" mkdir "%OUT%"
cd /d "%SRC%"
set "CFLAGS=/nologo /c /O2 /EHa /std:c++20 /W4 /MT /DWIN32 /D_CRT_SECURE_NO_WARNINGS /DSENTAI_SCENE_HOLD /I"%SHARED%" /I"%SRC%""
cl.exe %CFLAGS% plugin_main.cpp /Fo"%OUT%\plugin_main.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% game_state.cpp /Fo"%OUT%\game_state.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\controller.cpp" /Fo"%OUT%\controller.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\presentation.cpp" /Fo"%OUT%\presentation.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\json_lite.cpp" /Fo"%OUT%\json_lite.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\npc_voice.cpp" /Fo"%OUT%\npc_voice.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\world_events.cpp" /Fo"%OUT%\world_events.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
cl.exe %CFLAGS% "%SHARED%\ipc_client.cpp" /Fo"%OUT%\ipc_client.obj"
if errorlevel 1 exit /b %ERRORLEVEL%
link.exe /nologo /DLL /MAP:"%OUT%\SkyrimLEAIChat.map" /IMPLIB:"%OUT%\SkyrimLEAIChat.lib" /OUT:"%OUT%\SkyrimLEAIChat.dll" ^
  "%OUT%\plugin_main.obj" "%OUT%\game_state.obj" "%OUT%\controller.obj" "%OUT%\ipc_client.obj" ^
  "%OUT%\presentation.obj" "%OUT%\json_lite.obj" "%OUT%\npc_voice.obj" "%OUT%\world_events.obj" ^
  ws2_32.lib winmm.lib user32.lib
if errorlevel 1 exit /b %ERRORLEVEL%
echo Built "%OUT%\SkyrimLEAIChat.dll". Runtime installation is a separate, explicit step.
exit /b 0
