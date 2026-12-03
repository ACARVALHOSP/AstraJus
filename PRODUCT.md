# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Advogados membros de pequenos e médios escritórios de advocacia brasileiros (2–10 advogados), que compartilham clientes e processos com colegas de equipe. Uso predominantemente em desktop com tela larga; acesso móvel eventual mas não o cenário principal.

Contexto real de uso: o advogado alterna entre o painel e audiências, petições e o Claude Desktop — o AstraJus é a fonte de verdade do escritório para clientes, processos e publicações do DJEN.

## Product Purpose

Plataforma integrada de gestão processual para escritórios de advocacia brasileiros. Conecta as APIs públicas do CNJ (DataJud e DJEN) a um fluxo de trabalho jurídico completo: publicações capturadas por OAB, capa do processo preenchida sozinha, prazos calculados e conferidos, atividades e agenda, documentos e minutas com assinatura eletrônica, e financeiro (honorários, horas, cobranças). Expõe os mesmos dados ao Claude Desktop via MCP, eliminando a cópia-cola entre sistemas.

Sucesso: o escritório acompanha todos os processos ativos, recebe alertas de novas publicações antes do prazo, transforma a publicação em prazo e peça em poucos cliques e mantém o histórico de cada processo e de cada cobrança num único lugar — sem depender de planilhas ou e-mail.

## Positioning

Plataforma auto-hospedada com controle total dos dados: roda no VPS do próprio escritório, sem SaaS, sem dependência de fornecedor, sem cobrança por assento. O escritório é dono do banco de dados, das credenciais e do servidor — as integrações habilitadas enviam os dados necessários às respectivas APIs externas (Google, Asaas, ZapSign, e-mail e, de forma opcional e anonimizada, IA).

**Undecided:** Evolução para modelo SaaS com subscrição e per-seat pricing está prevista no futuro; não há prazo nem decisões de arquitetura confirmadas para essa transição.

## Operating Context

- Sistema judiciário federal brasileiro (CNJ): DataJud (processos e movimentações), DJEN / Comunica PJe (publicações e intimações), CJPG (jurimetria de magistrados)
- Números de processo CNJ (20 dígitos) e registro OAB como identificadores primários
- Prazos processuais: feriados forenses do TJSP por comarca, monitoramento com expiração de 180 dias
- Claude Desktop como cliente MCP para consultas assistidas por IA sem cópia-cola
- Google Drive (pasta por processo) e Google Calendar (eventos), Asaas (boleto e Pix), ZapSign (assinatura) e Brevo/SMTP (e-mail) como integrações externas opcionais
- Deploy via Docker + Caddy no VPS do escritório; deploy automático por GitHub Actions (`main` para backend e legado, `astrajus-radix` para o painel `/radix/`)

## Capabilities and Constraints

**Painel web (`/radix/`, React + Radix Themes):**
- Autenticação Bearer token (sem cookies; compatível com MCP), permissões por área (ver e alterar, somente ver, sem acesso) aplicadas no servidor
- Início: *Meu dia* (kanban de atividades) e *Escritório* (prazos, atrasos, publicações a revisar, valores vencidos); anotar rápido
- Publicações por OAB: captura automática e manual, destino (cliente ou parte contrária), criar ou vincular processo, prazo sugerido, minuta de 1 clique, caçador de alvarás e triagem opcional
- Clientes e contatos (PF/PJ, CNPJ pela BrasilAPI, CEP), processos com capa automática (DataJud + DJEN), posição do cliente, movimentações, vínculos e pasta no Drive
- Atividades, agenda (mês, semana, dia, .ics, Google Agenda e Meet), calculadora de prazos (CPC, CLT, CPP) e Prazo Blindado (contraprova e dossiê SHA-256)
- Documentos: modelos DOCX, PDF e assinatura pela ZapSign
- Financeiro: lançamentos, contratos de honorários com parcelas, horas, inadimplência e cobranças Asaas
- Pesquisa: DataJud, DJEN, TPU, jurisprudência e jurimetria do TJSP; módulos opcionais (incluindo o dossiê antiabusivo)
- Central de notificações, busca global, visões salvas de tabelas, assistente *Montar pela OAB*
- Máximo 5 monitoramentos por usuário; expiração automática após 180 dias sem publicação nova

**Servidor MCP (20 tools):** consulta e monitoramento (`consultar_processo_datajud`, `buscar_processos_datajud`, `consultar_movimentos_datajud`, `consultar_tpu`, `consultar_publicacoes_djen`, `consultar_processo_unificado`, `baixar_certidao_djen`, `buscar_feriados_forenses`, `status_apis`, `monitorar_publicacoes`, `listar_monitoramentos`, `renovar_monitoramento`, `remover_monitoramento`) e de módulo (`consultar_jurimetria_cjpg`, `consultar_jurisprudencia_tjsp`, `perfil_decisorio_magistrado`, `cacar_alvaras`, `listar_alvaras`, `verificar_citacoes`, `avaliar_dossie_antiabusivo`). Lista sempre atual em `notas/ferramentas-mcp.md`.

**Stack:** Python 3.12 ASGI próprio, React 19 + TypeScript + Radix Themes + TanStack Query/Table (Vite), SQLite com migrações, APScheduler, Docker. A interface legada em Carbon (`/app`, `static/`) permanece servida, sem novas funcionalidades.

**Constraints:**
- Painel novo em Radix Themes (padrões em `DESIGN.md`); sem frameworks CSS externos, sem diálogos nativos soltos
- Idioma da interface: português brasileiro
- SQLite local; sem banco externo
- Datas de prazo são sugestões: o advogado revisa antes de confirmar

## Brand Commitments

- **Nome do produto:** AstraJus
- **Componentes:** Radix Themes no painel `/radix/` (tema claro e escuro, cor de destaque à escolha), conforme `DESIGN.md`; Carbon apenas na interface legada
- **Idioma:** português brasileiro em toda a interface
- **Vocabulário de domínio (CONTEXT.md — vinculante):**
  - *Consulta* — busca pontual manual via API; evitar: Busca, Pesquisa
  - *Histórico* — registro automático local das últimas consultas; evitar: Log, cache de busca
  - *Favorito* — processo marcado manualmente; evitar: Salvo, Marcado
  - *Monitoramento* — acompanhamento recorrente configurado pelo usuário; evitar: Alerta, Assinatura, Inscrição

## Evidence on Hand

- Em produção: painel React em `frontend/` e backend Python na raiz; interface legada em `static/`
- Glossário de domínio: `CONTEXT.md`
- Documentação de features e arquitetura: `README.md`, `docs/` e o cofre de notas `notas/INDEX.md`
- Porta HTTP padrão 8000; servidor com `python server.py --transport http`, painel em desenvolvimento com `npm run dev` em `frontend/`
- Tipografia Inter + JetBrains Mono (números CNJ); sem logo ou paleta própria além do tema Radix

## Product Principles

1. **Dados no controle do escritório** — o escritório controla o banco, as credenciais e o servidor, além de escolher quais integrações externas habilitar.
2. **Consulta como ponto de partida** — o fluxo começa pelos tribunais (DataJud, DJEN), não por preenchimento manual; os dados chegam do judiciário, não são digitados pelo usuário.
3. **Vocabulário preciso** — Consulta, Monitoramento, Histórico e Favorito têm definições distintas que a interface deve reforçar, não diluir.
4. **IA sem atrito** — o servidor MCP expõe os mesmos dados do painel ao Claude Desktop; o advogado não precisa copiar e colar entre sistemas.
5. **Implantação leve** — um único processo Python serve MCP, API e painel; sem banco externo, sem serviço gerenciado, sem dependência de runtime além do Python e do Docker.
