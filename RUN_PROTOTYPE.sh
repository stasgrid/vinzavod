#!/bin/bash
echo "🏭 ЗАПУСК РАБОТАЮЩЕГО ПРОТОТИПА"
echo "================================="
echo ""
echo "🦀 Rust API: factory-engine с autopilot endpoints"
echo "📊 UI: HTML dashboards (control-center, openchoreo)"
echo "🔧 Компоненты: OpenHands, Kata, OpenChoreo (как есть)"
echo ""

# Check binary
if [ ! -f "rust/target/release/factory-engine" ]; then
    echo "❌ Бинарник не найден!"
    echo "   Запустите сборку: cd rust && ~/.cargo/bin/cargo build --release"
    exit 1
fi

echo "✅ factory-engine найден"
echo ""

# Kill existing
pkill -f factory-engine && echo "⏹️  Остановлен старый процесс"
sleep 1

# Run
echo "🚀 Запуск на http://127.0.0.1:8793 ..."
echo ""

cd rust && ./target/release/factory-engine -data ../data/changes &
ENGINE_PID=$!

sleep 2

# Test
if curl -s http://127.0.0.1:8793/api/autopilot/status > /dev/null 2>&1; then
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "✅ ПРОТОТИП ЗАПУЩЕН!"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo ""
    echo "📊 Control Center:"
    echo "   http://127.0.0.1:8793/static/control-center.html"
    echo ""
    echo "📈 OpenChoreo Dashboard:"
    echo "   http://127.0.0.1:8793/static/openchoreo-dashboard.html"
    echo ""
    echo "🔧 API Status:"
    echo "   http://127.0.0.1:8793/api/autopilot/status"
    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "PID: $ENGINE_PID"
    echo "⏹️  Остановить: pkill -f factory-engine"
    echo ""
else
    echo "❌ Не удалось запустить"
    echo "Логи: journalctl -f | grep factory-engine"
fi
