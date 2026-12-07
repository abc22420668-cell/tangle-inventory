@echo off
REM 建置 Tangle 庫存／採購管理系統（在 Windows 命令提示字元執行）
setlocal
cd /d "%~dp0"

echo [1/3] 執行測試...
".venv\Scripts\python.exe" -m pytest -q || goto :error

echo [2/3] 打包 exe...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --onedir ^
  --name TangleInventory --collect-all opencc run.py || goto :error

echo [3/3] 打包後自我檢查...
".venv\Scripts\TangleInventory.exe" --smoke >nul 2>&1
if exist "dist\TangleInventory\TangleInventory.exe" (
  "dist\TangleInventory\TangleInventory.exe" --db "%TEMP%\tangle_build_check.db" --smoke "%TEMP%\tangle_build_check.json"
) else goto :error

echo.
echo 完成：dist\TangleInventory\TangleInventory.exe
exit /b 0

:error
echo 建置失敗，請看上面訊息。
exit /b 1
