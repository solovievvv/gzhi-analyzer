@echo off
echo === Сборка Windows .exe ===

echo [1/3] Устанавливаем зависимости...
python -m pip install pyinstaller -r requirements.txt
if errorlevel 1 exit /b 1

echo [2/3] Собираем .exe...
pyinstaller expense_analyzer.spec --clean
if errorlevel 1 exit /b 1

echo [3/3] Готово!
echo Файл: dist\AnalyzDebitCredit.exe
pause
