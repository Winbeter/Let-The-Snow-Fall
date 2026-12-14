SNOWFALL FOR WINDOWS 10 / 11
============================

INSTALL
  1. Unzip this folder: right-click the zip > "Extract All...".
  2. Double-click install.bat.
     - If Windows warns about running it, choose "More info" > "Run anyway" (or "Run").
     - If Python isn't installed, it offers to install it for you.
     - Keep all the files from the zip together (install.bat needs the .whl file).
  3. It asks whether Snowfall should start when you sign in, then starts it.

USE
  - Click the snowflake in the system tray (bottom right, maybe hidden under the ^
    arrow) for Settings. Right-click it for Pause, the snowplow, and Quit.
  - Opening "Snowfall" from the Start menu while it's running also opens Settings.
  - "Behind windows" (the default) shows snow only on your wallpaper. Switch to
    "In front of windows" in Settings to have it fall over everything.
  - It pauses itself while a fullscreen or borderless game is focused.
    In Settings > Other you can also freeze it whenever another window is focused.
  - Shove snow sideways with the mouse to roll a snowball. Hover a ball, then
    click and drag to pick it up; stack three balls to build a snowman. Slam a ball
    into the snow (or throw it hard) and it smashes, sending snow flying up.
  - Move a window sideways and its snow slides and falls off the sides.
  - Once the snow is deep, an igloo builds itself on each monitor (on flat snow
    only). Break it with snowballs, clicks, a fast mouse swipe, or the snowplow.
  - Deep pits in the snow fill with water. Penguins from the igloos come out to
    swim in it and go home when it's covered. Rare polar bears hunt the other
    animals. All of these can be switched off in Settings > Fun.
  - Once the snow is deep, foxes and hares visit: keep the mouse still and they
    come to look, move it gently over them to pet them, click them to make them hop.
    They also play with snowmen, and sometimes knock their heads off or topple them.
  - Gore (switch off in Settings > Fun): the snowplow and falling snowballs squash
    animals and the bloody snow stays red for good. The plow also knocks snowmen apart.

UPDATE
  Unzip the new version and double-click install.bat again. Your settings are kept.

UNINSTALL
  Double-click uninstall.bat.

TROUBLESHOOTING
  Run this in Command Prompt to see any error messages:
    "%LOCALAPPDATA%\Snowfall\venv\Scripts\python.exe" -m snowfall -v

Files: %LOCALAPPDATA%\Snowfall (program), %APPDATA%\snowfall.json (settings).
