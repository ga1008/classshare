#!/bin/sh
set -eu

service="${1:-main}"
if [ "$service" = "material-export-worker" ]; then
  shift
  exec python -u -m classroom_app.material_export_worker "$@"
fi

mkdir -p \
  /app/attendance \
  /app/chat_logs \
  /app/data \
  /app/homework_submissions \
  /app/logs \
  /app/rosters \
  /app/shared_files \
  /app/storage/chunked_uploads \
  /app/storage/global_files

case "$service" in
  main)
    shift || true
    if [ "${LANSHARE_PUBLISH_STATIC:-0}" = "1" ]; then
      python /app/tools/publish_static_assets.py
    fi
    exec python -u main.py "$@"
    ;;
  ai)
    shift || true
    exec python -u ai_assistant.py "$@"
    ;;
  mailer)
    shift || true
    exec python -u email_worker.py "$@"
    ;;
  blog-crawler)
    shift || true
    exec python -u ai_blog_crawler_worker.py "$@"
    ;;
  agent-worker)
    shift || true
    exec python -u agent_task_worker.py "$@"
    ;;
  scheduler)
    shift || true
    exec python -u scheduled_task_dispatcher.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
