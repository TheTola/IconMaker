# Icon Forge on Windows

Use 64-bit Python 3.13 and Inno Setup 6. Run this from the project folder to prepare the existing virtual environment, install the pinned Python packages, build Icon Forge, and compile its installer.

~~~powershell
.\Build-Windows.ps1
~~~

Pass `-InnoCompiler` with the full path to `ISCC.exe` if it is installed elsewhere.

The packaged app is `build\release-dist\IconMaker\IconMaker.exe`. It runs alongside the rest of its package directory. The installer is `build\release-installer\IconForge-Setup-<version>.exe`. The build reads the release version from `AppIdentity.py` and checks both the file and product versions in each executable. When changing the release version, update `IconMaker.iss` and `IconMaker.versioninfo` to match.

Run the regression tests with the same virtual environment.

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
~~~

The tests use a temporary Archive and temporary settings. They exercise PNG and SVG conversion, cancellation and retry, the optional Archive comparison, and the Archive and conversion controls.
