@echo off
setlocal
cd /d "%~dp0"
if not exist "config\mesh.yaml" copy /y "config\mesh.example.yaml" "config\mesh.yaml" >nul
if not exist "config\selectors.json" copy /y "config\selectors.example.json" "config\selectors.json" >nul
set MESH_OPEN_UI=1
".venv\Scripts\python.exe" -m gemini_mesh.cli ui
if errorlevel 1 pause
