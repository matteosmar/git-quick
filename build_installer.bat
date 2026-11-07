@echo off
REM Crea l'installatore di GitQuick e lo mette sul desktop. Doppio clic per usarlo.
cd /d "%~dp0"
set SETUP_NAME=GitQuick_Installa_7nov_v1_2_0

if not exist assets\icon.ico python make_icon.py
python -m PyInstaller --noconfirm --windowed --name GitQuick --icon assets\icon.ico --version-file version_app.txt --add-data "assets;assets" --collect-all tkinterdnd2 --collect-all customtkinter --hidden-import win32crypt --hidden-import win32com.client gitquick.py
if errorlevel 1 ( echo ERRORE nella compilazione del programma & pause & exit /b 1 )

python make_payload.py
if errorlevel 1 ( echo ERRORE nella creazione del pacchetto & pause & exit /b 1 )

python -m PyInstaller --noconfirm --onefile --windowed --name %SETUP_NAME% --icon assets\icon.ico --version-file version_setup.txt --add-data "payload.zip;." --add-data "assets;assets" --collect-all customtkinter installer.py
if errorlevel 1 ( echo ERRORE nella creazione dell'installatore & pause & exit /b 1 )

copy /Y "dist\%SETUP_NAME%.exe" "%USERPROFILE%\Desktop\%SETUP_NAME%.exe" >nul
if not exist releases mkdir releases
copy /Y "dist\%SETUP_NAME%.exe" "releases\%SETUP_NAME%.exe" >nul
echo.
echo Fatto: %SETUP_NAME%.exe e' sul desktop.
timeout /t 3 >nul
