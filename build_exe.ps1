$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$pyi = Join-Path $PSScriptRoot ".venv\Scripts\pyinstaller.exe"
$dll = Join-Path $PSScriptRoot ".venv\Lib\site-packages\vgamepad\win\vigem\client\x64\ViGEmClient.dll"
$ico = Join-Path $PSScriptRoot "assets\app.ico"

if (-not (Test-Path $pyi)) {
    throw "PyInstaller not found in .venv. Run: .\.venv\Scripts\pip.exe install pyinstaller"
}
if (-not (Test-Path $dll)) {
    throw "ViGEmClient.dll not found at $dll"
}

# Generate crisp multi-resolution app icon if not present
New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "assets") | Out-Null
& $py -c @"
from PIL import Image, ImageDraw
img = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([12, 12, 244, 244], radius=56, fill=(230, 0, 18, 255))
d.rounded_rectangle([54, 82, 202, 168], radius=32, fill=(255, 255, 255, 255))
d.ellipse([44, 118, 106, 196], fill=(255, 255, 255, 255))
d.ellipse([150, 118, 212, 196], fill=(255, 255, 255, 255))
d.ellipse([76, 104, 108, 136], fill=(230, 0, 18, 255))
d.ellipse([152, 98, 174, 120], fill=(230, 0, 18, 255))
d.ellipse([174, 120, 196, 142], fill=(230, 0, 18, 255))
d.ellipse([130, 120, 152, 142], fill=(230, 0, 18, 255))
d.ellipse([152, 142, 174, 164], fill=(230, 0, 18, 255))
img.save(r'$ico', format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
print('Icon generated:', r'$ico')
"@

& $pyi `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "SwitchPro2Driver" `
    --icon "$ico" `
    --add-binary "$dll;vgamepad/win/vigem/client/x64" `
    --add-data "$ico;assets" `
    --collect-submodules bleak `
    --collect-all winrt `
    --hidden-import pystray._win32 `
    --hidden-import PIL._tkinter_finder `
    --exclude-module pytest `
    --exclude-module _pytest `
    launcher.py

Write-Host ""
Write-Host "Build succeeded:" (Join-Path $PSScriptRoot "dist\SwitchPro2Driver.exe")
