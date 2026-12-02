# Проверка внутреннего production-контура

Дата: 16 ноября 2026. Контекст `k3d-openchoreo`; одна машина, CPU inference. Фактические проверки проводились через HTTP/браузер/CLI, с настоящими PostgreSQL, MLflow, Ollama и Kubernetes. Изолированные fixture/provider doubles использовались только для контролируемых внешних границ тестов.

| Область | Подтверждённое поведение |
|---|---|
| HTTPS | Доверенный частный CA, Chromium без ignoreHTTPSErrors; TLS1.2/1.3; edge только127.0.0.1/172.29.0.1; CA signing key вне его mount |
| Общая учётная запись | Один пароль открывает Forge, MLflow и нативную консоль через Thunder SSO; старые ai.localhost и component/root console URLs перенаправлены на HTTPS |
| Сессии и роли | Непрозрачная DB-backed cookie; admin и реальный SRE/viewer проверены; viewer не загружает/обучает/создаёт MLflow experiment; forged identity/CSRF отклонены |
| Выход | Forge401, MLflow401, native refresh cookie удалена, native refresh401; следующий вход требует пароль IdP. Offline JWT ограничены15мин, мгновенный глобальный отзыв не заявлен |
| Приватность логов | Новый реальный OAuth вход:8значений codes/state/cookies отсутствуют в5источниках логов; значения в evidence не сохранены. Обнаруженный штатный Backstage incomingRequest с query отключён поддерживаемой конфигурацией |
| AI | Реальные embeddings и локальный ответ про Орион/FORGE-7319 с источниками;13документов/39векторов. Обновлены только5точно совпавших исходных авторских руководств; пользовательские документы сохранены |
| ML | Два UI обучения seed43/trees25 и seed44/trees35 завершены; фактические MLflow params совпали. Реальная зарегистрированная модель предсказывает setosa;9версий/9запусков |
| Разработка |3шаблона/10руководств, мобильный viewport390×844 без overflow, восстановление сессии,0необработанных JSошибок |
| Нативные операции | WorkflowRun ml-iris-internal-production45/30 успешно; Cron retrieval-quality выполнен с3найденными источниками; worker читает актуальные данные |
| Продвижение | Защищённый immutable release2.0.1 продвинут в staging, rollback2.0.0 подтверждён /version; development/staging/production оставлены2.0.0 |
| Контейнеры |10runningcustompods non-root/dropALL/no-escalation/RuntimeDefault/read-only root, отдельные tmp/socket/PVC;9собственных project namespaces PodSecurity restrictedv1.36; root privileged pod отклонён серверным dry-run |
| OpenBao |2.5.1 pinned, исходные shares/cluster/root/auth/policy/KV/audit сохранены; свежая остановленная копия перенесена на новый retained RaftPVC.7точных проверок данных, перезапуск и snapshot restore в изоляции пройдены; старый PVC сохранён |
| ESO | StoreValid и все секреты синхронизированы после cutover; реальные приложения продолжают работать |
| Логическое восстановление | Зашифрованный пакет полностью расшифрован/проверен.3БД восстановлены в offline matchingPGimage:5/71/12таблиц; совпали13документов/39векторов/9версий/9runs. Прочитаны63artifactfiles/8551108байт |
| Автоматизация | Проверены аварийный journal/resume, сохранение блокировки orphan subprocess, unknown-stop timeout, OnDelete pod revisions, безопасный retention минимум3копии, локальные health/alerts и6userunits |

Доказательства живых проверок сохраняются локально в ignored `generated/`: internal-production-browser.json, integrated-logout.json, auth-log-privacy.json, internal-logical-restore.json, internal-promotion.json. Закрытые backup/status/inventory находятся вне git в `~/openchoreo/private`; реальных секретов в отчёте нет. Данные и образы имеют конкретные версии/digest; приложения используют reviewed image internal-b2dd1be (sha256 aec3f4c62ab444a93f4df045d4c0f26b3a0e68beaccf143404c3f4a571a1a32d).

AI Hero: независимые проверки identity/UI/storage/deployment/operations завершены после исправлений. Проверка аварийного backup выявила и устранила две P1; проверка deployment — два P2. Приватность native access log проверена дополнительно на реальном входе. Итоговая широкая проверка Standards/Spec от фиксированной базы e633683 до432e430: обе PASS, материальных открытых замечаний нет. [Подробности review](REVIEW.md).

Границы: HA и переживание потери машины не заявлены. Внешнее backup-хранилище, независимое хранение ключа и внешняя доставка alerts не настроены. Полный перенос и запуск всего кластера на другой машине не репетировался; восстановление отдельных реальных PostgreSQL/OpenBao и проверка SQLite не заменяют этот тест. После обычной перезагрузки нужен ручной Shamir unseal; автоматический resume относится к подтверждённому собственному backup-обслуживанию. Нагрузка маленьких CPU-моделей ограничена ресурсами хоста; production/staging среды здесь локальные.

Последний холодный checkpoint после всех изменений:23SQLite integrity checks,65аутентифицированных файлов,2285682039байт encrypted,119.83секунд на полный цикл. SHA256: `bc4ac6944019e5964f019ef152a2c47fe19496229c684ef38adaa2a57a96f24f`. Кластер возвращён, maintenance/journal отсутствуют; health проверяет50workloads/43trafficservices/12secret resources, local=healthy, backup=ok. Off-machine остаётся unconfigured/unverified.

Расписание установлено и активно: backup03:15, health5мин, TLSrenew02:45;6units проходят systemd-analyze verify. Userlinger включён. Свежие70infra/storage/recovery +76application +4controlledbrowser теста прошли; отдельно реальная браузерная проверка всех приложений/ролей и сквозного выхода пройдена без отключенияTLS.

Из этого же финального cold checkpoint выполнено физическое восстановление PGDATA (с пустыми служебными каталогами) в offline matchingPGimage. PostgreSQL запустился; все3БД,13документов/39векторов/9версий/9запусков совпали. Из восстановленного artifactPVC все9skopsмоделей загружены fixedallowlist и дали setosa на контрольных features. Изоляция Docker network=none, исходные PVC не монтировались. Evidence: generated/internal-cold-physical-restore.json. Первые попытки harness пропускали пустые каталоги и не были объявлены успешными; исправленная процедура прошла. Это подтверждает восстановление реальных БД/моделей из холодной копии, сохраняя отдельно неподтверждённый полный перенос control plane на другой хост.

Финальная проверка после cold restart: документы/векторы/runs и все3зависимости ready; worker чтение200, обучение403, logout403, predictsetosa. Повторная живая SSO/интегрированная logout-проверка прошла. Порты собственных Docker-контейнеров подтверждены только loopback/privategateway, socket mounts отсутствуют;systemd timers active,health serviceResult=success.
