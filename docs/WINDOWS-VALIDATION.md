# Roteiro de validação no Windows (Fases 1 a 5)

Objetivo: confirmar no PC real tudo o que só foi testado no Linux ou com mock.
Comece por um cartão de memória pequeno e só depois passe para um HD grande.
Anote o resultado de cada item (ok / falhou + mensagem).

## 0. Preparação

```powershell
python --version                 # 3.11 ou mais novo
exiftool -ver                    # deve imprimir a versão
ffmpeg -version                  # winget install Gyan.FFmpeg
cd caminho\do\attic
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,heic]"
pytest                           # esperado: 107 passed
```

ExifTool: as versões recentes para Windows vêm num zip com `exiftool(-k).exe` **e** a pasta
`exiftool_files`. Renomeie o .exe para `exiftool.exe` e mantenha a pasta ao lado dele.

Use um catálogo de teste, para não misturar com o real:

```powershell
$env:ATTIC_DB = "$HOME\attic\catalog-teste.db"
```

## 1. Cartão de memória

```powershell
attic register "Cartao teste" F:\
attic volumes                    # a coluna serial deve vir preenchida (8 dígitos hex)
attic scan "Cartao teste"
attic metadata
attic report
```

- [ ] O serial aparece em `volumes`.
- [ ] `metadata` termina com **0 errors**. Se der erro em todos, o problema está no casamento de
      `SourceFile` com o caminho (barras e maiúsculas); mande a saída para o agente.
- [ ] Abra o catálogo (ex.: DB Browser for SQLite) e confira `capture_date`, `camera_make` e `camera_model` em 3 fotos.
- [ ] **Vídeo de celular:** compare o `capture_date` com o horário real da gravação.
      Se estiver 3 horas adiantado, a data QuickTime está em UTC. Isso é esperado e será corrigido depois.
      Anote a diferença.

## 2. Troca de letra

- [ ] Ejete o cartão, mude a letra dele em *Gerenciamento de Disco* (ex.: F: → K:) e rode `attic metadata` de novo.
      Ele deve encontrar o cartão (nada de "waiting for offline drives").
- [ ] Com o leitor de cartões **vazio**, rode `attic metadata`: não pode aparecer o aviso "Não há disco na unidade".

## 3. Nomes difíceis

Crie numa pasta de teste do cartão ou de um pendrive:

- um arquivo `Férias São João – ação 😀.jpg` (uma foto real copiada);
- uma pasta com caminho total **acima de 260 caracteres**, com uma foto dentro
  (ex.: crie pastas aninhadas com nomes longos pelo PowerShell: `New-Item -ItemType Directory -Path "\\?\F:\a...\b..."`).

- [ ] Os dois aparecem no catálogo depois de `scan`.
- [ ] Os dois recebem metadados em `metadata`. Se o caminho longo falhar só no ExifTool, anote: a solução provável é
      a opção `-api WindowsLongPath=1`.

## 4. Duplicatas

Copie 2–3 fotos do cartão para outra pasta do mesmo cartão (ou registre um segundo pendrive com cópias).

```powershell
attic hash
attic dupes
attic serve                  # abrir http://localhost:8765
```

- [ ] `dupes` lista os grupos esperados.
- [ ] Na tela `/duplicates`, "Keep this one" muda a escolha, e ela persiste após rodar `attic dupes` de novo.
- [ ] Pelo Mac: `attic serve --host 0.0.0.0` e abrir `http://IP-do-PC:8765` (o Firewall do Windows vai perguntar).

## 5. Miniaturas, fotos parecidas, pastas e RAW

Use o cartão do item 1. Para ter casos reais, copie para uma pasta do pendrive:
uma pasta inteira do cartão, 3–4 fotos reenviadas pelo WhatsApp (que recomprime) e, se tiver,
uma foto de iPhone (HEIC) e um par RAW + JPEG.

```powershell
attic hash
attic dupes                      # agora lista também as pastas duplicadas
attic visual                     # miniaturas vão para $HOME\attic\thumbs (ao lado do catálogo)
attic similar
attic pairs
attic serve
```

- [ ] `visual` termina sem erros nas fotos e vídeos normais; HEIC entra (se falhar, anote a mensagem).
- [ ] Vídeo de celular na vertical: a miniatura aparece em pé.
- [ ] Em `/duplicates` aparecem as miniaturas.
- [ ] Em `/folders`, a pasta copiada aparece como "identical" ao lado da original; o botão muda o keeper.
- [ ] Em `/similar`, as fotos do WhatsApp aparecem no grupo da original, e a original vem sugerida.
- [ ] **Falsos positivos:** algum grupo junta fotos diferentes (ex.: duas fotos parecidas da mesma cena)?
      Anote quantos. Se houver muitos, teste `attic similar --distance 4`; se faltar foto recomprimida, `--distance 8`.
- [ ] `pairs` encontra os pares RAW + JPEG.

## 6. Plano de organização

```powershell
attic metadata
attic plan
attic serve                      # abas Dates, Events e Plan
```

- [ ] **Vídeos de celular:** o horário em `/plan` (pasta do dia) bate com o dia real da gravação, inclusive vídeos gravados depois das 21h.
- [ ] **Dates:** fotos do WhatsApp aparecem agrupadas por pasta e data, e "Confirm" funciona.
- [ ] **Events:** uma viagem real aparece como sugestão, e um dia comum não aparece. Dê um nome e confira a pasta em `/plan`.
- [ ] **Plan:** as pastas de origem com nomes de faculdade, trabalho ou documentos caem na área certa.
      Anote os casos errados: eles vão virar palavras-chave ou regras.
- [ ] Crie uma regra (`attic rule add "PastaX" "Trabalho/X"`), rode `attic plan` de novo e confira.

## 7. AV1 (Fase 4)

```powershell
attic video probe
attic encode presets             # os nvenc-* não podem aparecer como "not available"
attic video list
```

- [ ] Escolha 3–4 vídeos reais: um 4K da câmera, um de celular na vertical, um HDR (iPhone) e um com áudio PCM, se tiver.
      Pegue os ids em `/video` ou no catálogo, rode `attic encode test <ids>` e depois `attic encode run`.
- [ ] Compare os arquivos de `work\tests` num player, lado a lado, e escolha o preset (botão "Use this preset" em `/video`).
- [ ] Em um vídeo aprovado: data, GPS e modelo da câmera aparecem nas propriedades do arquivo (ExifTool) e no Fotos/Mac.
- [ ] O vídeo vertical continua em pé; o HDR continua HDR na TV ou no celular.
- [ ] Anote a velocidade (minutos de vídeo por minuto de encode).

## 8. Sync (Fase 5) — com uma pasta de teste primeiro

Antes de usar a pasta real do Sync, faça com uma pasta comum:

```powershell
attic config sync_dir D:\teste-sync
attic sync next --max-gb 5
attic sync copy
attic sync status
attic sync undo 1                # os arquivos saem para a pasta work\undo, nada é apagado
```

- [ ] Os arquivos copiados abrem e têm a data original.
- [ ] Repetir `attic sync copy` não copia de novo.
- [ ] Depois, com a pasta real do Sync: um lote pequeno, esperar o app terminar, `attic sync uploaded <n>`.
- [ ] `attic discards` gera um CSV que abre certo no Excel (acentos).

## 9. HD grande (depois que o cartão passar)

- [ ] Anote o tempo de `scan`, `metadata`, `hash`, `visual` e `similar`, a quantidade de arquivos, o tamanho do `catalog-teste.db` e da pasta `thumbs`.
- [ ] Interrompa o `scan` com Ctrl+C no meio e rode de novo: ele tem que terminar normalmente.
- [ ] Se o HD foi disco de sistema de um Windows antigo: o `scan` deve dizer "Skipped N junctions/links"
      e **não** pode listar nada de `C:\Users` do PC atual.
- [ ] HD com setores ruins (se houver algum): o `scan` termina, e os erros aparecem em `scan_errors`.

## O que mandar de volta para o agente

A lista acima com ok/falhou, a saída completa de qualquer comando que falhou e os tempos do item 9.
