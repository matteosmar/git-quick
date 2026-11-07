@echo off
REM Ricompila GitQuick e ricrea il collegamento sul desktop. Doppio clic per usarlo.
cd /d "%~dp0"
if not exist assets\icon.ico python make_icon.py
python -m PyInstaller --noconfirm --windowed --name GitQuick --icon assets\icon.ico --add-data "assets;assets" --collect-all tkinterdnd2 --collect-all customtkinter --hidden-import win32crypt --hidden-import win32com.client gitquick.py
if errorlevel 1 ( echo ERRORE nella compilazione & pause & exit /b 1 )
powershell -NoProfile -Command "$ws=New-Object -ComObject WScript.Shell; $l=$ws.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\GitQuick.lnk'); $l.TargetPath='%~dp0dist\GitQuick\GitQuick.exe'; $l.WorkingDirectory='%~dp0dist\GitQuick'; $l.IconLocation='%~dp0assets\icon.ico'; $l.Save()"
echo.
echo Fatto: GitQuick ricompilato e collegamento aggiornato.
timeout /t 3 >nul
