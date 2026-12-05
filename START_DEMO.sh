#!/bin/bash
echo "🏭 ЗАПУСК РАБОТАЮЩЕГО ПРОТОТИПА - Контрольный центр винзавода"
echo "=============================================================="
echo ""

# Используем venv из software-factory
PYTHON=~/software-factory/.venv/bin/python

if [ ! -f "$PYTHON" ]; then
    echo "❌ Ошибка: venv software-factory не найден"
    echo "   Путь: $PYTHON"
    exit 1
fi

echo "✅ Python venv найден"
echo ""

# Убиваем старый процесс если есть
pkill -f control_center_api.py 2>/dev/null

echo "🚀 Запускаем API на http://127.0.0.1:8793 ..."
echo ""

# Запускаем
$PYTHON factory/control_center_api.py > /tmp/control_center.log 2>&1 &
API_PID=$!

sleep 2

# Проверяем
if curl -s http://127.0.0.1:8793/ > /dev/null 2>&1; then
    echo "✅ API ЗАПУЩЕН!"
    echo ""
    echo "┌─────────────────────────────────────────────────────────────┐"
    echo "│  🎯 ОТКРОЙТЕ В БРАУЗЕРЕ:                                    │"
    echo "├─────────────────────────────────────────────────────────────┤"
    echo "│  📊 Control Center Dashboard:                               │"
    echo "│     http://127.0.0.1:8793/control-center                    │"
    echo "│                                                               │"
    echo "│  📈 OpenChoreo Observability:                               │"
    echo "│     http://127.0.0.1:8793/openchoreo-dashboard              │"
    echo "│                                                               │"
    echo "│  📚 API Documentation:                                       │"
    echo "│     http://127.0.0.1:8793/docs                              │"
    echo "└─────────────────────────────────────────────────────────────┘"
    echo ""
    echo "📋 API PID: $API_PID"
    echo "📄 Логи: /tmp/control_center.log"
    echo ""
    echo "⏹️  Остановить: pkill -f control_center_api.py"
    echo ""
else
    echo "❌ Ошибка запуска API"
    echo "📄 Логи:"
    tail /tmp/control_center.log
    exit 1
fi
