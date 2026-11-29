"""Testa scripts/limpar_imagens.sh com um gcloud falso; nao toca no Google Cloud."""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'limpar_imagens.sh'
IMAGEM = 'us-central1-docker.pkg.dev/projeto/repo/solar-agente'

GCLOUD_FALSO = textwrap.dedent('''\
    #!/usr/bin/env bash
    dir="$(dirname "$0")"
    case "$1 $2" in
      "run services")
        [ -f "$dir/falha_servico" ] && exit 1
        cat "$dir/servico.json" ;;
      "run revisions")
        cat "$dir/rev_$4" ;;
      "artifacts docker")
        if [ "$4" = "list" ]; then
          cat "$dir/imagens.json"
        else
          echo "$5" >> "$dir/apagadas"
          [ -f "$dir/falha_delete" ] && exit 1
          exit 0
        fi ;;
    esac
''')


def digest(n):
    return 'sha256:' + format(n, '064x')


def sha(n):
    return format(n, '040x')


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq'), 'precisa de bash e jq')
class LimparImagensTeste(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        gcloud = self.dir / 'gcloud'
        gcloud.write_text(GCLOUD_FALSO)
        gcloud.chmod(gcloud.stat().st_mode | stat.S_IEXEC)

    def preparar(self, total, em_producao, tags_como_texto=False, extras=()):
        imagens = []
        for n in range(1, total + 1):
            tags = [sha(n)]
            imagens.append({
                'version': digest(n),
                'createTime': f'2026-11-{n:02d}T10:00:00Z',
                'tags': ','.join(tags) if tags_como_texto else tags,
            })
        imagens.extend(extras)
        (self.dir / 'imagens.json').write_text(json.dumps(imagens))
        trafego = [{'revisionName': f'rev-{n}', 'percent': 100 // len(em_producao)}
                   for n in em_producao]
        trafego.append({'revisionName': 'rev-sem-trafego', 'percent': 0})
        (self.dir / 'servico.json').write_text(json.dumps({'status': {'traffic': trafego}}))
        for n in em_producao:
            (self.dir / f'rev_rev-{n}').write_text(f'{IMAGEM}@{digest(n)}\n')

    def rodar(self, **extra):
        env = dict(os.environ)
        env.update({
            'PATH': f'{self.dir}{os.pathsep}{env["PATH"]}',
            'IMAGEM': IMAGEM,
            'SERVICO': 'solar-agente',
            'REGIAO': 'us-central1',
            'PROJETO': 'projeto',
        })
        env.update(extra)
        return subprocess.run(['bash', str(SCRIPT)], env=env,
                              capture_output=True, text=True)

    def apagadas(self):
        arquivo = self.dir / 'apagadas'
        if not arquivo.exists():
            return set()
        return set(arquivo.read_text().split())

    def test_mantem_as_tres_mais_recentes_e_apaga_o_resto(self):
        self.preparar(total=6, em_producao=[6])
        resultado = self.rodar(TAG_ATUAL=sha(6))
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertEqual(self.apagadas(), {f'{IMAGEM}@{digest(n)}' for n in (1, 2, 3)})

    def test_nunca_apaga_imagem_em_producao_mesmo_antiga(self):
        self.preparar(total=6, em_producao=[2])
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertEqual(self.apagadas(), {f'{IMAGEM}@{digest(n)}' for n in (1, 3)})

    def test_aceita_tags_como_texto_e_ignora_imagens_sem_tag_de_commit(self):
        extras = [
            {'version': digest(100), 'createTime': '2026-10-01T10:00:00Z', 'tags': []},
            {'version': digest(101), 'createTime': '2026-10-02T10:00:00Z', 'tags': 'latest'},
        ]
        self.preparar(total=5, em_producao=[5], tags_como_texto=True, extras=extras)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertEqual(self.apagadas(), {f'{IMAGEM}@{digest(n)}' for n in (1, 2)})

    def test_simular_nao_apaga(self):
        self.preparar(total=6, em_producao=[6])
        resultado = self.rodar(SIMULAR='1')
        self.assertEqual(resultado.returncode, 0)
        self.assertEqual(self.apagadas(), set())
        self.assertIn('Apagaria', resultado.stdout)

    def test_sem_ler_o_servico_nao_apaga_nada(self):
        self.preparar(total=6, em_producao=[6])
        (self.dir / 'falha_servico').write_text('')
        resultado = self.rodar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(self.apagadas(), set())
        self.assertIn('Nada foi apagado', resultado.stdout)

    def test_falha_ao_apagar_avisa_sobre_permissao(self):
        self.preparar(total=4, em_producao=[4])
        (self.dir / 'falha_delete').write_text('')
        resultado = self.rodar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('roles/artifactregistry.repoAdmin', resultado.stdout)

    def test_manter_invalido_falha(self):
        self.preparar(total=4, em_producao=[4])
        resultado = self.rodar(MANTER='0')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(self.apagadas(), set())


if __name__ == '__main__':
    unittest.main()
