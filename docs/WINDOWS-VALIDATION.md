# Roteiro de validação no Windows (Fases 1 e 2)

Objetivo: confirmar no PC real tudo o que só foi testado no Linux ou com mock.
Comece por um cartão de memória pequeno e só depois passe para um HD grande.
Anote o resultado de cada item (ok / falhou + mensagem).

## 0. Preparação

```powershell
python --version                 # 3.11 ou mais novo
exiftool -ver                    # deve imprimir a versão
cd caminho\do\attic
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
pytest                           # esperado: 19 passed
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
attic volumes                # a coluna serial deve vir preenchida (8 dígitos hex)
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

## 5. HD grande (depois que o cartão passar)

- [ ] Anote o tempo de `scan`, `metadata` e `hash`, a quantidade de arquivos e o tamanho do `catalog-teste.db`.
- [ ] Interrompa o `scan` com Ctrl+C no meio e rode de novo: ele tem que terminar normalmente.
- [ ] Se o HD foi disco de sistema de um Windows antigo: o `scan` deve dizer "Skipped N junctions/links"
      e **não** pode listar nada de `C:\Users` do PC atual.
- [ ] HD com setores ruins (se houver algum): o `scan` termina, e os erros aparecem em `scan_errors`.

## O que mandar de volta para o agente

A lista acima com ok/falhou, a saída completa de qualquer comando que falhou e os tempos do item 5.
