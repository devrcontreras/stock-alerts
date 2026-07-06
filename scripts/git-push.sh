#!/usr/bin/env bash
# Publica la rama actual en origin con mensajes de error claros en español.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

BRANCH="$(git branch --show-current)"
REMOTE="${1:-origin}"

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "❌ Este directorio no es un repositorio git." >&2
  exit 1
fi

if ! git rev-parse HEAD >/dev/null 2>&1; then
  echo "❌ No hay commits en la rama '$BRANCH'." >&2
  echo "   Git no puede hacer push de una rama vacía." >&2
  echo "" >&2
  echo "   Ejecuta primero:" >&2
  echo "     git add ." >&2
  echo "     git commit -m \"Initial commit\"" >&2
  echo "     ./scripts/git-push.sh" >&2
  exit 1
fi

if ! git remote get-url "$REMOTE" >/dev/null 2>&1; then
  echo "❌ No existe el remoto '$REMOTE'." >&2
  echo "   Configúralo con:" >&2
  echo "     git remote add origin git@github.com:USUARIO/stock-alerts.git" >&2
  exit 1
fi

if git rev-parse --abbrev-ref --symbolic-full-name "@{u}" >/dev/null 2>&1; then
  echo "→ Push a $REMOTE ($BRANCH, upstream ya configurado)..."
  git push "$REMOTE" "$BRANCH"
else
  echo "→ Primer push: configurando upstream $REMOTE/$BRANCH ..."
  git push --set-upstream "$REMOTE" "$BRANCH"
fi

echo "✅ Push completado."
