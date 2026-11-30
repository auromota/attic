# Handoff — Organizador de Arquivos

Documento de transição para o agente que assume a implementação daqui em diante.
Leia este arquivo inteiro, depois `docs/SPEC.md` (especificação completa) e `CLAUDE.md` (regras do projeto).

Data do handoff: 29/11/2026.

---

## 1. Contexto em uma página

O usuário tem muitos anos de arquivos acumulados em vários HDs, SSDs e cartões de memória:
fotos, vídeos (incluindo 4K direto da câmera, nunca comprimido) e arquivos de todos os tipos.
Ele suspeita de muita duplicação, e o conteúdo está bagunçado e em risco, porque depende de HDs domésticos.

**Objetivo:** um programa local que
1. cataloga todos os discos,
2. remove duplicatas,
3. organiza tudo por regras, com IA sugerindo e o usuário confirmando em lote,
4. comprime para AV1 os vídeos escolhidos, pasta a pasta ou arquivo a arquivo (nunca automático),
5. entrega a estrutura final para upload no **Sync** (sync.com).

**Volume:** 6 a 9 TB depois da deduplicação, talvez menos de 5 TB depois da compressão.

**Máquina alvo:** PC com Windows e GPU **RTX 5060 Ti**, usada para AV1 via NVENC e para a IA local.
O usuário também tem um Mac. Ele pode revisar pelo navegador, mas não renderiza: Mac não tem encode AV1 em hardware.

---

## 2. Preferências do usuário (obrigatórias)

- **Todo o código em inglês:** identificadores, comentários, mensagens de CLI e textos da UI. Isso vale mesmo conversando em português.
  Os nomes das pastas de destino do usuário (ex.: `Galeria Pessoal`, `_Para Apagar`) são dados dele e ficam em português.
- **Nunca fazer commit nem `git add` sem pedido explícito.**
- Conversa com o usuário em português do Brasil.
- Ele prefere entender as opções antes de decidir. Para decisões de regra e organização, pergunte com opções concretas.

---

## 3. Decisões já tomadas (com o porquê)

| Tema | Decisão | Motivo |
| --- | --- | --- |
| Linguagem | Python 3.11+ | Ecossistema para hash, EXIF e orquestração de ffmpeg/ExifTool |
| Catálogo | SQLite, um arquivo `catalog.db` | Decisões tomadas com o disco desconectado; fácil de fazer backup |
| UI | Web local (FastAPI + Jinja2, server-rendered) | Mais rápido que UI nativa; o Mac acessa pela rede (`--host 0.0.0.0`) |
| Distribuição | `pip install -e .` / `python -m attic`; `.exe` via PyInstaller só no fim | Iterar rápido primeiro |
| Hash | XXH3 para dedup; SHA-256 reservado para verificar cópias na Fase 5 | Velocidade de disco, não de CPU |
| Identidade do disco | Número de série do volume (Win32 `GetVolumeInformationW`) | Reconhece o HD mesmo com outra letra |
| Upload | **Sync não tem API pública nem suporte no rclone** → o programa copia para a pasta local do app do Sync | Única via confiável |
| Vídeo | AV1 via NVENC (HandBrakeCLI ou ffmpeg), preset escolhido testando 3–4 vídeos reais | GPU muito mais rápida; qualidade validada pelo usuário |
| Compressão | Nunca automática; marcação por herança (pasta → arquivo) | Alguns originais precisam ser preservados |
| Segurança | Nunca apagar: tudo vai para `_Para Apagar`, esvaziado manualmente; todo movimento logado | Arquivos insubstituíveis |

### Regras de organização definidas com o usuário

- **Galeria Pessoal** = só arquivos com EXIF de câmera/celular, com fotos e vídeos juntos.
  Estrutura `AAAA/MM - Mês/AAAA-MM-DD/`. Um evento confirmado substitui os dias que cobre (`AAAA-MM-DD a DD - Nome`) e fica no mês em que começou.
- **Eventos:** sugeridos por agrupamento no tempo/GPS. O usuário só nomeia ou recusa.
- **Sem data confiável:** inferir a data pelo nome do arquivo, pela pasta e pelos vizinhos; o usuário confirma.
- **Recebidas (WhatsApp etc.) e prints:** a IA separa em "provável descarte" (memes etc.) e "tem valor".
  O descarte passa por revisão em grade e depois vai para `_Para Apagar`. O que tem valor vai para uma área da vida; foto pessoal recebida pode ir para a galeria, marcada como recebida.
- **Áreas da vida (nível de cima):** `Trabalho/`, `Documentos Pessoais/`, `Estudos/`, `Projetos e Hobbies/`, além de `_Triagem/` e `_Para Apagar/`.
  A subdivisão interna de cada área será proposta **depois** de ver o inventário real.
- **IA local (CLIP na GPU):** só sugere; o usuário confirma em lote.
- **Regras do usuário** (ex.: `D:\Clientes\X` → `Trabalho/X`) têm prioridade sobre tudo: IA, palavras-chave e até o EXIF de câmera.
- **Decidido em 30/11/2026:**
  - **Eventos:** são sugeridos para viagens (dias seguidos longe de casa, pelo GPS; "casa" é o lugar com mais fotos em cada ano) e para dias cheios (sessão com 40 ou mais fotos).
  - **Pausa:** 6 horas sem fotos separam uma sessão da outra.
  - **Recebidas:** uma foto pessoal recebida vai para a subpasta `Recebidas` dentro do dia (ou do evento).
  - **Fuso dos vídeos:** a data UTC dos vídeos de celular é convertida pelo fuso do GPS; sem GPS, usa `America/Sao_Paulo`.
  - **Regras explícitas:** as regras do usuário vêm antes de tudo, inclusive da galeria.
  - **`_Para Apagar`:** não é copiado para lugar nenhum; vira uma lista (CSV), e os arquivos ficam nos HDs antigos.
  - **`_Triagem`:** sobe para o Sync como `_Triagem`, sem precisar estar resolvida.

---

## 4. O que já está implementado (Fases 1 a 5; falta o CLIP)

Código em `attic/` (o pacote e o comando se chamavam `organizer` até 30/11/2026), com 107 testes em `tests/`. Rodou de ponta a ponta no Linux com discos simulados; os 5 testes da interface web só rodam onde o FastAPI estiver instalado.

| Módulo | Faz |
| --- | --- |
| `db.py` | Schema SQLite (v1): `volumes`, `scans`, `scan_errors`, `files`, `duplicate_resolutions`. WAL ligado. |
| `volumes.py` | `register`, `locate` (procura o serial em todas as letras A–Z), `list_all`, `get_by_name` |
| `paths.py` | Prefixo `\\?\` para caminhos longos no Windows; caminhos relativos com `/` no catálogo |
| `scanner.py` | Varredura **somente leitura**, retomável; ignora pastas e arquivos de sistema; preserva hash e metadados de arquivos inalterados (mesmo tamanho + mtime); marca `missing` o que sumiu |
| `metadata.py` | ExifTool em lotes de 200 via argfile UTF-8 (`-json -n`); extrai data de captura, make/model, dimensões e duração |
| `hashing.py` | Funil: tamanho único → ignorado; parcial (início + fim, 64 KB cada); completo (XXH3-128) só quando o parcial colide. Arquivos ≤ 128 KB: o parcial já é o completo |
| `duplicates.py` | Grupos, resumo do espaço recuperável, escolha do arquivo a manter (metadados > caminho descritivo > mais antigo); a escolha do usuário sobrevive ao `auto_resolve` |
| `reports.py` | Totais por disco, tipo e ano; trabalho pendente |
| `cli.py` | `register`, `volumes`, `scan`, `metadata`, `hash`, `dupes`, `report`, `serve` |
| `folders.py` | Pastas cujo conteúdo inteiro existe em outra pasta (idênticas ou contidas); só a maior é listada; uma decisão muda o keeper de todos os arquivos |
| `visual.py` | Uma leitura por foto gera miniatura (cache ao lado do catálogo) e pHash de 64 bits; vídeo: um frame via ffmpeg; HEIC com `pillow-heif` opcional |
| `similar.py` | Quase-duplicatas: busca por distância de Hamming (índice por blocos, sem comparar todos com todos), grupos por união; sugere a maior resolução; decisão por arquivo |
| `pairs.py` | Pares RAW + JPEG (mesmo nome-base + mesma data, ou mesma pasta quando falta data) |
| `db.py` | Migrações de schema (`MIGRATIONS`); o catálogo está na v3 |
| `timezones.py` + `metadata.py` | Data de vídeo de celular: UTC → fuso do GPS (`timezonefinder`, offline) ou Brasília; `CreationDate` com fuso (iPhone) tem prioridade; câmeras dedicadas gravam hora local |
| `dates.py` | Inferência de data: nome do arquivo, numeração vizinha, vizinhos na pasta, nome da pasta, mtime; confirmação por lote (pasta + data) |
| `events.py` | Sugestão de viagens e dias cheios; nomes de pasta de evento; decisões preservadas entre execuções |
| `plan.py` | Destino proposto por arquivo (fluxo da SPEC), regras do usuário, palavras-chave de pasta, triagem, `_Para Apagar`; confirmação em lote (galeria por mês) |
| `video.py` | ffprobe (codec, bitrate, 10 bits, HDR), estimativa de economia, marcação por herança sobre a estrutura planejada |
| `encode.py` | Fila AV1 persistente (NVENC ou SVT-AV1), áudio preservado (PCM → ALAC), cor/HDR, checagem de duração e decodificação completa, ExifTool, quadros antes/depois, aprovação, teste de preset |
| `consolidate.py` | Lotes por pasta planejada com limite de tamanho, cópia com SHA-256 via pasta de staging, trava até o upload ser marcado, desfazer (move, nunca apaga), realocação, relatório de HDs que podem ser aposentados, lista de descartes |
| `settings.py` | `sync_dir`, `work_dir`, `encode_preset` gravados no catálogo |
| `ai.py` | Contrato do CLIP: rótulos, rotas por rótulo, `store_labels()`; o modelo ainda não roda (precisa do PC) |
| `web/` | Dashboard (`/`), duplicatas com miniaturas (`/duplicates`), pastas duplicadas (`/folders`), fotos parecidas (`/similar`), datas (`/dates`), eventos (`/events`), plano (`/plan`) e `/thumbs/{id}` |

**Fluxo de uso:** veja `README.md`.

### Ainda não testado (precisa do PC com Windows)

1. **ExifTool real:** o `metadata.py` só foi testado com mock, porque não deu para instalar o ExifTool no ambiente de nuvem.
   Confirmar: o casamento de `SourceFile` com os caminhos do Windows (barras e maiúsculas), o charset UTF-8 com acentos e as datas de vídeos QuickTime (geralmente em UTC).
2. **Serial do volume e `locate()`** trocando a letra do drive.
3. **Caminhos longos** (> 260 caracteres) e nomes com acentos/emoji.
4. **Desempenho** em um HD real de vários TB: tempo de varredura, tamanho do banco.
5. **Cartões de memória e HDs com erro de leitura:** conferir se `scan_errors` registra tudo e se a varredura continua.

---

## 5. O que falta fazer (em ordem sugerida)

### Etapa 0 — Colocar para rodar no Windows
- Criar o repositório Git (o usuário decide onde; sugestão: GitHub privado) **sem commitar por conta própria**.
- Instalar Python, ExifTool e as dependências; rodar `pytest`.
- Testar com um cartão de memória pequeno e depois com um HD; corrigir o que aparecer na lista da seção 4.

### Etapa 1 — Completar a Fase 2 (feito em 30/11/2026, falta validar no Windows)
- Pastas duplicadas, quase-duplicatas por pHash, pares RAW + JPEG e miniaturas: implementados (ver seção 4).
- Ainda não feito: quase-duplicatas de **vídeo** (mesma duração e data com resolução diferente) e miniatura de **RAW** (prévia embutida via ExifTool `-PreviewImage`).
- A distância padrão do pHash (6 bits de 64) precisa ser calibrada com fotos reais.

### Etapa 2 — Fase 3 (organização) — feita em 30/11/2026, exceto o CLIP
Falta: o comando `attic classify` com `open_clip` + PyTorch CUDA (preenche `ai_labels`; o planejador já usa), a grade de descarte de recebidas (depende dos rótulos) e a proposta de subdivisão das áreas depois do inventário real. Decidido: regras explícitas do usuário vêm antes de tudo, inclusive da galeria (fotos de trabalho em `Clientes/X` vão para a regra e não entram em eventos).

Plano original:
- Tabela de **destinos propostos** (`file_id → target_path, reason, confidence, status`) e tabela de **regras do usuário**.
- Classificador por sinais: EXIF de câmera → galeria; padrões de nome (`WhatsApp Image`, `Screenshot`, `IMG-AAAAMMDD-WA`); pasta de origem; tipo.
- **Agrupamento de eventos:** fotos ordenadas por data, quebradas quando o intervalo passar de um limiar (ex.: algumas horas) e/ou o GPS saltar; viagens de vários dias = dias seguidos longe do local habitual.
- **Inferência de data** para fotos sem EXIF.
- **CLIP local** (ex.: `open_clip` com PyTorch CUDA): zero-shot em rótulos como meme, documento, recibo, captura de tela, paisagem, pessoas, slide.
- **Telas de revisão em lote:** confirmar evento, grade de descarte, fila de `_Triagem`.
- Depois do inventário real, **propor a subdivisão de cada área** ao usuário.
- Por enquanto isso só gera o *plano* no catálogo; a cópia física acontece na Fase 5.

### Etapa 3 — Fase 4 (AV1) — implementada em 30/11/2026
Falta no PC: confirmar que o `av1_nvenc` funciona na RTX 5060 Ti com os presets `nvenc-cq28/32/36`, rodar o teste de preset com vídeos reais (4K, HDR, celular na vertical) e escolher. Limitações conhecidas: metadados de masterização HDR10 e camadas Dolby Vision não são preservados; trilhas de telemetria (GoPro) são descartadas.

Plano original:
- Marcação por herança (`Manter original` / `Comprimir` / `Decidir depois`) sobre a estrutura planejada.
- Sugestão de candidatos via ffprobe (codec, bitrate, resolução), ordenada pela economia estimada.
- **Teste de preset:** converter 3–4 vídeos reais com configurações diferentes (`av1_nvenc` com CQ/preset variados) e mostrar a comparação ao usuário.
- Fila persistente de encode; preservar áudio, HDR e 10 bits; restaurar metadados com ExifTool; verificar a duração; mostrar o par antes/depois.
- O original só vai para `_Para Apagar` depois da confirmação.

### Etapa 4 — Fase 5 (consolidação e Sync) — implementada em 30/11/2026
Não dá para detectar pelo programa quando o app do Sync termina o upload: o usuário marca o lote como enviado. A pasta de staging fica ao lado da pasta do Sync (mesmo disco). Falta decidir o tamanho de lote, o disco de trabalho e o uso do Vault.

Plano original:
- Copiar em lotes para a pasta local do Sync seguindo o plano, com **verificação SHA-256** de cada cópia.
- Log de movimentos (origem → destino, hash) que permita desfazer.
- Liberar o próximo lote só depois de o app do Sync terminar o upload; avaliar a pasta **Vault** do Sync.
- Recomendar ao usuário manter um HD com a cópia final (regra 3-2-1); ele ainda não respondeu.

### Por último
- Empacotar como `.exe` (PyInstaller), se o usuário quiser.

---

## 6. Questões em aberto com o usuário

- Manter um HD com a cópia final, além do Sync?
- Onde fica o repositório?
- Qual disco de trabalho será usado para montar os lotes (sugestão: 1–2 TB livres)?
- Usar ou não a pasta Vault do Sync?
- Preset AV1 final (decidido no teste com vídeos reais).
- Subdivisão interna das áreas da vida (decidida depois do inventário).

---

## 7. Como começar (sugestão de primeira mensagem para o novo agente)

> Estou retomando um projeto. Leia `docs/HANDOFF.md`, `docs/SPEC.md` e `CLAUDE.md` neste repositório.
> Depois rode os testes e me ajude a validar as Fases 1 e 2 no meu Windows com um cartão de memória pequeno.
