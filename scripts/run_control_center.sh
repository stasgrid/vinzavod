#!/bin/bash
# Запуск контрольного центра винзавода

echo "🏭 Запуск контрольного центра винзавода..."
echo ""

# Check dependencies
echo "📋 Проверка зависимостей:"

if [ -f ".venv/bin/python" ]; then
    echo "  ✅ Python venv найден"
    PYTHON=".venv/bin/python"
elif command -v python3 &> /dev/null; then
    echo "  ⚠️  Используем системный python3"
    PYTHON="python3"
else
    echo "  ❌ Python не найден"
    exit 1
fi

# Install requirements if needed
if ! $PYTHON -c "import fastapi" 2>/dev/null; then
    echo "  📦 Установка FastAPI..."
    $PYTHON -m pip install fastapi uvicorn 2>/dev/null || pip install fastapi uvicorn
fi

# Check OpenHands
if [ -f ".venv-agent/bin/python" ]; then
    echo "  ✅ OpenHands venv найден"
else
    echo "  ⚠️  OpenHands venv не найден (опционально)"
fi

# Check GitHub CLI
if command -v gh &> /dev/null; then
    echo "  ✅ GitHub CLI установлен"
else
    echo "  ⚠️  GitHub CLI не найден (опционально)"
fi

echo ""
echo "🚀 Запуск API на http://127.0.0.1:8793"
echo ""
echo "📊 Откройте в браузере:"
echo "   Control Center: http://127.0.0.1:8793/control-center"
echo "   OpenChoreo UI:  http://127.0.0.1:8793/openchoreo-dashboard"
echo "   API Docs:       http://127.0.0.1:8793/docs"
echo ""
echo "⏹️  Остановить: Ctrl+C"
echo ""

# Run API
exec $PYTHON factory/control_center_api.py
