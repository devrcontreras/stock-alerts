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
  PUSH_CMD=(git push "$REMOTE" "$BRANCH")
else
  echo "→ Primer push: configurando upstream $REMOTE/$BRANCH ..."
  PUSH_CMD=(git push --set-upstream "$REMOTE" "$BRANCH")
fi

PUSH_OUTPUT="$("${PUSH_CMD[@]}" 2>&1)" && {
  echo "$PUSH_OUTPUT"
  echo "✅ Push completado."
  exit 0
}

echo "$PUSH_OUTPUT" >&2

if grep -qi "Permission to .* denied to" <<< "$PUSH_OUTPUT"; then
  DENIED_USER="$(sed -n 's/.*denied to \([^ ]*\).*/\1/p' <<< "$PUSH_OUTPUT" | head -1 | tr -d '.')"
  REMOTE_URL="$(git remote get-url "$REMOTE" 2>/dev/null || echo "$REMOTE")"
  echo "" >&2
  echo "❌ Permiso denegado en GitHub." >&2
  echo "   Remoto:  $REMOTE_URL" >&2
  echo "   Cuenta SSH activa: ${DENIED_USER:-desconocida}" >&2
  echo "" >&2
  echo "   La clave SSH usada no tiene acceso de escritura a ese repo." >&2
  echo "   Opciones:" >&2
  echo "     1. Agregar '${DENIED_USER:-tu usuario}' como colaborador en el repo de GitHub" >&2
  echo "     2. Cambiar el remoto al repo de tu cuenta:" >&2
  echo "          git remote set-url origin git@github.com:${DENIED_USER}/stock-alerts.git" >&2
  echo "     3. Usar la clave SSH de la cuenta dueña del repo ( ~/.ssh/config )" >&2
  exit 128
fi

if grep -qi "Could not read from remote repository" <<< "$PUSH_OUTPUT"; then
  echo "" >&2
  echo "❌ No se pudo conectar al remoto. Verifica SSH:" >&2
  echo "     ssh -T git@github.com" >&2
  exit 128
fi

if grep -qi "no upstream branch\|set-upstream" <<< "$PUSH_OUTPUT"; then
  echo "" >&2
  echo "❌ Falta configurar upstream. Ejecuta:" >&2
  echo "     git push --set-upstream $REMOTE $BRANCH" >&2
  exit 128
fi

echo "" >&2
echo "❌ Push falló. Revisa el mensaje de git arriba." >&2
exit 128
