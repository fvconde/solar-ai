#!/usr/bin/env bash
# Apaga do Artifact Registry as imagens antigas do Solar, para o armazenamento
# nao crescer a cada deploy.
#
# Mantem sempre:
#   - as MANTER imagens mais recentes (padrao 3), para dar margem a rollback;
#   - a imagem do commit que acabou de ser publicado (TAG_ATUAL);
#   - toda imagem usada por uma revisao do Cloud Run que recebe trafego.
#
# So considera imagens com tag de commit (40 caracteres hex), que sao as que o
# CD cria. Se nao conseguir descobrir quais imagens estao em producao, para sem
# apagar nada.
#
# Variaveis obrigatorias: IMAGEM (regiao-docker.pkg.dev/projeto/repo/pacote,
# sem tag), SERVICO, REGIAO, PROJETO.
# Opcionais: MANTER (padrao 3), TAG_ATUAL, SIMULAR=1 (so lista, nao apaga).
#
# A conta de servico precisa de permissao de apagar versoes no repositorio
# (papel roles/artifactregistry.repoAdmin). Sem ela, o script avisa e sai com
# erro, mas o CD trata este passo como opcional.

set -euo pipefail

aviso() {
  echo "::warning::$*"
}

for var in IMAGEM SERVICO REGIAO PROJETO; do
  if [ -z "${!var:-}" ]; then
    echo "Erro: variavel $var nao configurada" >&2
    exit 1
  fi
done

MANTER="${MANTER:-3}"
if ! echo "$MANTER" | grep -Eq '^[1-9][0-9]*$'; then
  echo "Erro: MANTER deve ser um inteiro maior que zero: '$MANTER'" >&2
  exit 1
fi

TAG_ATUAL="${TAG_ATUAL:-}"
SIMULAR="${SIMULAR:-0}"

# 1. Digests das imagens que o Cloud Run esta servindo.
if ! servico_json=$(gcloud run services describe "$SERVICO" \
    --region "$REGIAO" --project "$PROJETO" --format=json); then
  aviso "Limpeza de imagens: nao consegui ler o servico $SERVICO. Nada foi apagado."
  exit 1
fi

revisoes=$(echo "$servico_json" | jq -r '
  [.status.traffic[]? | select((.percent // 0) > 0) | .revisionName // empty]
  | unique | .[]')

if [ -z "$revisoes" ]; then
  aviso "Limpeza de imagens: nenhuma revisao com trafego encontrada. Nada foi apagado."
  exit 1
fi

protegidos=""
for revisao in $revisoes; do
  imagem_rev=$(gcloud run revisions describe "$revisao" \
    --region "$REGIAO" --project "$PROJETO" \
    --format='value(status.imageDigest)') || imagem_rev=""
  digest="${imagem_rev##*@}"
  if ! echo "$digest" | grep -Eq '^sha256:[0-9a-f]{64}$'; then
    aviso "Limpeza de imagens: nao consegui o digest da revisao $revisao. Nada foi apagado."
    exit 1
  fi
  protegidos="$protegidos $digest"
done

# 2. Imagens do pacote, da mais nova para a mais antiga.
if ! imagens_json=$(gcloud artifacts docker images list "$IMAGEM" \
    --include-tags --format=json); then
  aviso "Limpeza de imagens: nao consegui listar $IMAGEM. Nada foi apagado."
  exit 1
fi

# Uma linha por imagem: "digest tag1,tag2". So entram as que tem tag de commit.
candidatas=$(echo "$imagens_json" | jq -r '
  map(. + {tags_lista: (
    (.tags // [])
    | if type == "array" then . else (tostring | split(",")) end
    | map(gsub("^\\s+|\\s+$"; "") | select(length > 0))
  )})
  | map(select(any(.tags_lista[]; test("^[0-9a-f]{40}$"))))
  | sort_by(.createTime) | reverse
  | .[] | "\(.version) \(.tags_lista | join(","))"')

mantidas=0
apagadas=0
falhas=0

while read -r digest tags; do
  [ -z "$digest" ] && continue

  motivo=""
  if [ "$mantidas" -lt "$MANTER" ]; then
    motivo="entre as $MANTER mais recentes"
  elif [[ " $protegidos " == *" $digest "* ]]; then
    motivo="em uso no Cloud Run"
  elif [ -n "$TAG_ATUAL" ] && [[ ",$tags," == *",$TAG_ATUAL,"* ]]; then
    motivo="commit atual"
  fi

  if [ -n "$motivo" ]; then
    echo "Mantendo $digest ($tags): $motivo"
    mantidas=$((mantidas + 1))
    continue
  fi

  if [ "$SIMULAR" = "1" ]; then
    echo "Apagaria $digest ($tags)"
    apagadas=$((apagadas + 1))
    continue
  fi

  echo "Apagando $digest ($tags)"
  if gcloud artifacts docker images delete "${IMAGEM}@${digest}" \
      --delete-tags --quiet; then
    apagadas=$((apagadas + 1))
  else
    falhas=$((falhas + 1))
  fi
done <<< "$candidatas"

echo "Resumo: $mantidas mantidas, $apagadas apagadas, $falhas falhas."

if [ "$falhas" -gt 0 ]; then
  aviso "Limpeza de imagens: $falhas imagens nao foram apagadas. Confira se a conta de servico de deploy tem o papel roles/artifactregistry.repoAdmin no repositorio."
  exit 1
fi
