# Organizador de Arquivos — Especificação

Versão de 28/11/2026. Exportada do documento original para acompanhar o repositório.

## Visão geral

Um programa local, rodando no Windows, que cataloga todos os HDs, SSDs e cartões, elimina duplicatas, organiza os arquivos por regras, comprime vídeos escolhidos para AV1 e entrega o resultado pronto para subir ao Sync.

- **Volume estimado:** 6 a 9 TB após deduplicação; possivelmente menos de 5 TB após compressão seletiva.
- **Usuário:** uma pessoa só, decidindo os casos ambíguos por uma interface no navegador (acessível também pelo Mac na rede local).

**Princípios inegociáveis**

1. **Nunca apagar automaticamente.** O programa só move para `_Para Apagar`; esvaziar é ação manual.
2. **Origem sempre rastreável.** Todo movimento fica registrado (disco, caminho original, hash), permitindo desfazer.
3. **Copiar, verificar, só então liberar.** Nenhum original é marcado como descartável antes de a cópia ter o hash conferido.
4. **Automação sugere, usuário confirma.** Decisões ambíguas viram filas de revisão em lote, nunca arquivo por arquivo quando evitável.
5. **Nada sai da máquina** exceto o upload final pelo app oficial do Sync. A IA de classificação roda local na GPU.

## Arquitetura e stack

Backend em Python com um catálogo SQLite central e interface web local; ferramentas externas consagradas fazem o trabalho pesado (hash, metadados, vídeo).

| Camada | Escolha | Por quê |
| --- | --- | --- |
| Linguagem | Python 3.12+ | Bibliotecas maduras para hash, EXIF, imagem e orquestração de processos |
| Catálogo | SQLite (um arquivo `catalog.db`) | Sobrevive a discos desconectados; consultável; fácil de fazer backup |
| Interface | Web local (FastAPI + front simples) em `localhost` | Mais rápido de construir que UI nativa; abre também pelo Mac na rede |
| Hash | xxHash (rápido) + SHA-256 (verificação final) | Dedup exata com custo baixo de CPU |
| Metadados | ExifTool + ffprobe | Datas, câmera, GPS, codec, bitrate |
| Similaridade visual | Hash perceptual (pHash) | Fotos quase iguais (redimensionadas, recomprimidas) |
| Classificação por IA | Modelo CLIP local na RTX 5060 Ti | Categoriza conteúdo sem enviar nada à internet |
| Vídeo | HandBrakeCLI ou ffmpeg com NVENC AV1 | Encoder AV1 em hardware da GPU |
| Distribuição | `python -m attic` no início; `.exe` via PyInstaller depois | Iteração rápida primeiro, empacotamento no fim |

**Onde roda:** testes e execução precisam do PC com Windows (discos físicos e GPU). O desenvolvimento segue com Claude Code no PC, num repositório Git.

**Tarefas longas:** todo processamento (varredura, hash, encode) roda em fila persistente no banco, com pausa e retomada. Desconectar um disco ou desligar o PC não perde progresso.

## Fase 1 — Inventário

Cada disco é conectado uma vez e catalogado por completo; depois disso, todas as decisões podem ser tomadas com ele desconectado.

1. **Registro do disco:** o usuário dá um nome ao volume (ex.: "HD Seagate 2TB azul"); o programa grava o número de série para reconhecê-lo depois.
2. **Varredura:** para cada arquivo, grava caminho, tamanho, datas do sistema e extensão. Ignora pastas de sistema (`$RECYCLE.BIN`, `System Volume Information`).
3. **Metadados:** ExifTool e ffprobe extraem data de captura, modelo da câmera, GPS, duração, resolução, codec e bitrate.
4. **Hash:** calculado sob demanda na Fase 2, só para arquivos com tamanho repetido (economiza horas de leitura).
5. **Miniaturas:** geradas para imagens e vídeos, usadas nas telas de revisão sem precisar do disco conectado. *(ainda não implementado)*

**Saída da fase:** um painel com total por disco, por tipo de arquivo e por ano, mais uma estimativa de quanto espaço as duplicatas ocupam.

**Cuidados com discos antigos:** leitura sequencial e sem escrita no disco de origem. Erros de leitura são registrados por arquivo, e os discos com muitos erros entram numa lista de "copiar primeiro".

## Fase 2 — Duplicatas

Duplicatas exatas são resolvidas quase sem input; quase-duplicatas sempre passam por revisão visual.

**Detecção exata (em funil, do mais barato ao mais caro):**

1. Agrupa por tamanho idêntico.
2. Hash parcial (primeiros e últimos 64 KB) dentro de cada grupo.
3. Hash completo só para quem empatou no parcial.

**Qual cópia manter (regra padrão, ajustável):** a que tem metadados mais completos; em empate, a de caminho mais descritivo (pasta com nome de evento vence `Nova pasta (3)`); em empate, a mais antiga. As outras viram referências no catálogo, e o caminho de origem de cada cópia fica guardado como pista para a organização.

**Quase-duplicatas:** *(ainda não implementado)*

- **Fotos:** pHash agrupa versões redimensionadas ou recomprimidas. A tela mostra o grupo lado a lado e sugere manter a de maior resolução.
- **RAW + JPEG** do mesmo clique são tratados como par, não como duplicata.
- **Vídeos:** mesma duração e data de captura com resoluções diferentes viram candidatos a duplicata.
- **Pastas inteiras duplicadas** (ex.: backup de backup) são detectadas e oferecidas como uma decisão única.

## Fase 3 — Organização

Cada arquivo recebe um destino sugerido a partir de sinais combinados. O usuário confirma em lote e só decide individualmente o que ficou ambíguo.

**Fluxo de decisão por arquivo** (a primeira resposta "sim" define o destino). Regras explícitas vêm antes das implícitas (decidido em 30/11/2026):

1. **Alguma regra do usuário se aplica?** Sim → destino definido pela regra (ex.: `D:\Clientes\X` → `Trabalho/X`), mesmo para fotos com EXIF de câmera (ex.: fotos de trabalho).
2. **Tem EXIF de câmera/celular?** Sim → Galeria Pessoal (ano/mês/dia). Sem data confiável: data inferida, usuário confirma.
3. **É foto recebida (WhatsApp etc.) ou print?** Sim → Triagem por IA: descarte → `_Para Apagar`; tem valor → área da vida.
4. **Senão:** IA + pasta de origem sugerem a área; com pouca confiança → `_Triagem`.

**Estrutura de destino**

```
Galeria Pessoal/                 ← só câmera/celular; fotos e vídeos juntos
  2019/
    03 - Março/
      2019-03-02/
      2019-03-12 a 15 - Viagem Floripa/   ← evento substitui os dias
Trabalho/
Documentos Pessoais/
Estudos/
Projetos e Hobbies/
_Triagem/                        ← o que o programa não resolveu
_Para Apagar/                    ← só o usuário esvazia
```

**Regras da Galeria Pessoal**

- **Critério de entrada:** EXIF com marca e modelo de câmera ou celular.
- **Hierarquia:** Ano / Mês / Dia. Um evento confirmado substitui as pastas dos dias que cobre e fica no mês em que começou.
- **Nomes de pasta com data ISO** (`AAAA-MM-DD`), para ordenar certo em qualquer sistema.
- **Eventos sugeridos** por agrupamento: sequência de fotos com intervalo curto entre si, ou em local (GPS) diferente do habitual. O usuário só nomeia ou recusa.
- **Quando sugerir evento** (decidido em 30/11/2026): viagens (dias seguidos longe de casa, pelo GPS) e dias cheios (sessão com 40+ fotos); uma pausa de 6 horas separa as sessões.
- **Vídeos de celular** gravam a hora em UTC: ela é convertida pelo fuso do GPS, ou pelo de Brasília sem GPS.
- **Sem data confiável no EXIF** (escaneadas, editadas, exportadas): o programa infere a data pelo nome do arquivo, pela pasta de origem e pelos arquivos vizinhos, e o usuário confirma.

**Fotos recebidas e prints de tela** (WhatsApp, Telegram, screenshots)

- A IA separa em **provável descarte** (memes, figurinhas, correntes) e **tem valor**.
- **Provável descarte:** grade de miniaturas; o usuário desmarca o que quer salvar e o resto vai para `_Para Apagar`.
- **Tem valor:** recebe uma área da vida sugerida (comprovante → Documentos Pessoais, slide de aula → Estudos). Uma foto pessoal recebida pode ir para a galeria, no dia correspondente, na subpasta `Recebidas`.

**Demais arquivos**

- A área da vida é sugerida pela IA (conteúdo), pelo tipo de arquivo e pela pasta de origem (ex.: `Faculdade/` → Estudos).
- A subdivisão interna de cada área (por empresa, curso, ano…) será proposta depois do inventário.
- Instaladores, caches e arquivos de sistema são sugeridos para `_Para Apagar`.

**Regras editáveis:** além das heurísticas, o usuário cria regras próprias do tipo "tudo que veio de `D:\Clientes\X` vai para `Trabalho/X`", aplicadas antes de qualquer heurística, da galeria e da IA.

## Fase 4 — Renderização seletiva (AV1)

Nenhum vídeo é convertido sem aprovação explícita. O programa só sugere candidatos e estima a economia.

**Marcação por herança**

- Cada pasta pode ser marcada como **Manter original**, **Comprimir** ou **Decidir depois**.
- Os arquivos herdam a marca da pasta mais próxima; exceções podem ser abertas arquivo a arquivo.
- A marca é aplicada sobre a estrutura **já organizada** (Fase 3), quando as pastas fazem sentido.

**Sugestão de candidatos:** vídeos 4K ou com bitrate alto, ainda no codec original da câmera (H.264/HEVC). A lista vem ordenada pela economia estimada.

**Encode**

- AV1 via NVENC na RTX 5060 Ti (HandBrakeCLI ou ffmpeg), em fila persistente.
- **Preset definido por teste:** antes do lote, 3 a 4 vídeos reais são convertidos em configurações diferentes, e o usuário compara visualmente e escolhe.
- Preserva resolução, taxa de quadros e todas as faixas de áudio; HDR e 10 bits são mantidos quando existirem.

**Depois de cada encode**

1. Copia os metadados de volta (data de gravação, GPS, câmera) com ExifTool e ajusta as datas do arquivo.
2. Verifica a conversão: duração igual à do original e arquivo legível do início ao fim.
3. Mostra um par antes/depois para conferência por amostragem.
4. O original vai para `_Para Apagar` só depois da confirmação do usuário.

## Fase 5 — Consolidação e upload para o Sync

O Sync não tem API pública nem suporte no rclone. Por isso, o programa não faz upload direto: ele monta a estrutura final numa pasta local e o app oficial do Sync sobe os arquivos.

1. **Montagem em lotes:** o programa copia uma área por vez (ex.: Galeria Pessoal/2019) para a pasta do Sync, lendo dos discos de origem conforme o catálogo indicar.
2. **Verificação local:** cada cópia tem o hash conferido contra o catálogo.
3. **Upload pelo app do Sync:** o programa acompanha se a fila do app esvaziou antes de liberar o próximo lote.
4. **Liberação de espaço:** só depois de o lote constar como sincronizado. Vale avaliar a pasta Vault do Sync, pensada para arquivamento sem manter cópia local (a confirmar).

**O que sobe (decidido em 30/11/2026):** tudo o que foi confirmado e tudo o que está em `_Triagem`, que sobe como `_Triagem`. O `_Para Apagar` não é copiado para lugar nenhum: vira uma lista revisável, e esses arquivos (incluindo os originais dos vídeos convertidos) continuam nos HDs antigos até você aposentá-los.

**Espaço de trabalho:** é preciso um disco de destino com folga para pelo menos um lote grande (sugestão: 1 a 2 TB livres).

**Tempo de upload:** a 100 Mbit/s reais, 1 TB leva cerca de 23 horas; o total pode levar semanas. A fila precisa tolerar dias de execução.

## Riscos, limitações e questões em aberto

| Risco | Mitigação |
| --- | --- |
| HD antigo falhar durante o processo | Inventário só lê; discos com erros vão para "copiar primeiro" |
| Apagar algo importante | Exclusão só manual, a partir de `_Para Apagar`; log permite desfazer |
| Perda de metadados na conversão | ExifTool restaura data, GPS e câmera após cada encode |
| IA classificar errado | IA só sugere; confirmação em lote pelo usuário |
| Nuvem como única cópia | Manter pelo menos um HD com a estrutura final (regra 3-2-1) |
| Upload de semanas interrompido | Lotes pequenos e verificação antes de liberar espaço |

**Limitações conhecidas**

- O encoder AV1 da GPU gera arquivos um pouco maiores que o SVT-AV1 (software) na mesma qualidade; em troca, é muito mais rápido.
- Os Macs não têm encode AV1 em hardware (nem o M5 Pro/Max), por isso a renderização fica no PC com Windows.
- Fotos sem EXIF e sem pistas no nome ou na pasta exigem decisão manual.

**Questões em aberto**

- [ ] Subdivisão interna de cada área da vida (decidir após o inventário)
- [ ] Preset AV1 final (decidir após o teste com vídeos reais)
- [ ] Disco de trabalho para a montagem dos lotes
- [ ] Uso da pasta Vault do Sync
- [ ] Manter um HD com a cópia final além do Sync? (pergunta ainda sem resposta)
- [ ] Onde fica o repositório do código (GitHub privado?)

## Fontes

- [Fórum do rclone: Sync.com sem API](https://forum.rclone.org/t/sync-com-transfer/5519)
- [TechPowerUp: Media Engine do M5 Pro/Max, sem encode AV1](https://www.techpowerup.com/346990/apple-debuts-m5-pro-and-m5-max-processors)
