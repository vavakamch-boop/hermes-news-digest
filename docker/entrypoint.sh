#!/usr/bin/env sh
# Convenience entrypoint. Honors the COMMAND env var:
#   COMMAND=worker        (default)
#   COMMAND=digest-once   (set DIGEST_KIND=morning|evening)
#   COMMAND=run-bot
set -e

case "${COMMAND:-worker}" in
  worker)        exec python -m app.main worker ;;
  digest-once)   exec python -m app.main digest-once --kind "${DIGEST_KIND:-morning}" ;;
  run-bot)       exec python -m app.main run-bot ;;
  *)             echo "Unknown COMMAND: ${COMMAND}" >&2; exit 2 ;;
esac
