# docs/01-PRD.md — Projeto extrator-publico (Fase 1)

## 1. Objetivo único do sistema

Fornecer um motor agendável em Python que extraia dados tabulares paginados de um servidor HTML local de teste (mock de portal de editais públicos), valide cada registro com esquema rígido (Pydantic) e persista os dados incrementalmente em SQLite — gravando apenas inserções, detectando alterações por hash SHA-256 e detectando remoções entre execuções — rodando 100% local na VM Ubuntu, sem serviços pagos, com logs estruturados e SQLite em modo WAL.

## 2. Requisitos Funcionais

RF-01. O motor deve ser executável localmente na VM Ubuntu por linha de comando e ser agendável (ex.: agendador interno ou cron do sistema), sem dependência de serviços externos pagos.
RF-02. Deve existir um servidor HTML local de teste (mock) que simule um portal de editais públicos, com paginação e variação de registros entre execuções (registros adicionados, alterados e removidos).
RF-03. O primeiro adaptador, construído pelo padrão Adapter Pattern, deve extrair tabelas paginadas do servidor HTML local de teste.
RF-04. Cada registro extraído deve ser validado contra um esquema rígido definido com Pydantic. Registros inválidos devem ser rejeitados e registrados em log, sem interromper a execução dos registros válidos.
RF-05. A persistência em SQLite deve ser incremental: apenas novos registros (ainda inexistentes no banco) são gravados como inserções.
RF-06. Alterações devem ser detectadas por hash SHA-256 do conteúdo do registro; se o hash de um registro existente diferir do armazenado, o registro deve ser atualizado no banco.
RF-07. Remoções devem ser detectadas entre execuções: registros que existiam no banco e não aparecem mais na fonte devem ser identificados como removidos.
RF-08. O sistema deve emitir logs estruturados (formato JSON) de todas as execuções: extração, validação, persistência, alterações, remoções e erros.
RF-09. O banco SQLite deve operar em modo WAL (Write-Ahead Logging).
RF-10. A arquitetura deve seguir o padrão Adapter Pattern, de modo que o motor de extração e persistência esteja desacoplado da fonte de dados e novos adaptadores possam ser adicionados sem alterar o motor. O único adaptador acoplado nesta fase é o do servidor HTML local de teste.

Total de requisitos funcionais: 10 (RF-01 a RF-10).

## 3. Requisitos Não-Funcionais

RNF-01. Execução 100% local na VM Ubuntu.
RNF-02. Zero serviços pagos e zero dependências externas pagas.
RNF-03. Implementação em Python.
RNF-04. Validação estrita de esquema com Pydantic.
RNF-05. Persistência em SQLite em modo WAL.
RNF-06. Logs estruturados em formato JSON.
RNF-07. Acoplamento fraco entre motor e fontes via Adapter Pattern.
RNF-08. Validação end-to-end repetível contra o servidor HTML local de teste (mock).

## 4. O que está FORA de escopo (Fase 1)

- Arquitetura detalhada de código e escolha de bibliotecas (pertence ao @TechLead-Arquiteto, Fase 2).
- Adaptadores para portais reais ou fontes externas ao servidor HTML local de teste.
- Interface gráfica de usuário.
- API REST ou qualquer serviço web exposto.
- Autenticação e autorização de usuários.
- Deploy em nuvem ou qualquer infraestrutura paga.
- Persistência em bancos de dados diferentes do SQLite.
- Agendamento distribuído ou multi-tenant.

## 5. Critérios de Aceite da Fase 1 (verificáveis por teste automatizado)

CA-01. Ao executar o motor na VM Ubuntu, pelo menos uma página paginada do servidor HTML local de teste é extraída e os registros válidos novos são inseridos no SQLite.
CA-02. Entre duas execuções, um registro existente na fonte cujo conteúdo alterou (hash SHA-256 diferente do armazenado) resulta em atualização correspondente no banco SQLite.
CA-03. Entre duas execuções, um registro que existia no banco e não aparece mais na fonte é detectado como remoção.
CA-04. Registros que não satisfazem o esquema Pydantic são rejeitados, registrados em log estruturado e não impedem o processamento dos registros válidos.
CA-05. O banco SQLite está em modo WAL, verificável via `PRAGMA journal_mode` retornando `wal`.
CA-06. Os logs de execução são emitidos em formato JSON estruturado, contendo pelo menos os campos de evento (extração/validação/persistência/erro) e timestamp.
CA-07. O único adaptador acoplado ao motor nesta fase é o adaptador do servidor HTML local de teste, implementado pelo padrão Adapter Pattern.

---

**Arquivo salvo:** `~/OpenBot/Shared/extrator-publico/docs/01-PRD.md`
**Requisitos fechados:** 10 funcionais (RF-01 a RF-10) + 8 não-funcionais (RNF-01 a RNF-08) + 7 critérios de aceite (CA-01 a CA-07).

O PRD está pronto. Aguardo validação do usuário antes de avançar para arquitetura e código. Controle devolvido ao @CTO-Orquestrador.
