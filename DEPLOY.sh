#!/bin/bash
set -e

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "🚀 ДЕПЛОЙ КОНТРОЛЬНОГО ЦЕНТРА ВИНЗАВОДА"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# Остановить старый процесс
echo "⏹️  Остановка старого процесса..."
pkill factory-engine 2>/dev/null || true
sleep 1

# Проверка binary
if [ ! -f "rust/target/release/factory-engine" ]; then
    echo "❌ Бинарник не найден!"
    echo "   Запустите: cd rust && cargo build --release"
    exit 1
fi

echo "✅ Бинарник найден"

# Создать data директорию
mkdir -p data/changes/{records,workspace,process,workflows,mcp}
echo "✅ Директории созданы"

# Запуск
echo ""
echo "🚀 Запуск factory-engine..."
cd rust && ./target/release/factory-engine -data ../data/changes > /tmp/factory-engine.log 2>&1 &
ENGINE_PID=$!
cd ..

sleep 3

# Проверка
if curl -s http://127.0.0.1:8793/api/autopilot/status > /dev/null 2>&1; then
    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "✅ КОНТРОЛЬНЫЙ ЦЕНТР ЗАПУЩЕН!"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo ""
    echo "🦀 API: http://127.0.0.1:8793"
    echo "📊 UI:  file://$(pwd)/static/control-center-clean.html"
    echo ""
    echo "PID: $ENGINE_PID"
    echo "Логи: /tmp/factory-engine.log"
    echo ""
    echo "⏹️  Остановить: pkill factory-engine"
    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
else
    echo ""
    echo "❌ Не удалось запустить!"
    echo "Смотрите логи: tail /tmp/factory-engine.log"
    exit 1
fi
