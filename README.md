# Gestor Sindical V2

Sistema separado do anterior (repositório e banco próprios, começa vazio).

## Usar no próprio computador
Requer Python 3.12 ou mais novo. Na pasta do projeto:

    pip install -r requirements.txt
    python -m scripts.rodar_local

Abra http://localhost:8000. Na primeira vez o terminal pede o acesso do **administrador geral** e o
nome e CNPJ da primeira empresa (os dados que já existirem passam a ser dela).

Arquivos de dados: `central.db` (empresas e administrador geral), `gsv2.db` (primeira empresa) e
`empresas/<cnpj>.db` (as demais). A cada início o sistema copia todos para `backups/` (mantém as 30
cópias mais recentes de cada). Cada administrador baixa a cópia da própria empresa em "Cópia de
segurança" e o administrador geral baixa a do cadastro. Guarde fora do computador; as cópias contêm
senhas codificadas.

## Empresas e acesso
- Cada empresa tem banco de dados, administrador e usuários próprios. Sindicatos, CCTs, contratos e
  configurações não são compartilhados.
- Entrada das empresas: primeiro o CNPJ, depois usuário e senha. A tela não informa se um CNPJ existe.
- Administração geral (http://localhost:8000/geral/entrar): cadastra empresas, altera nome e CNPJ,
  inativa (sem apagar dados) e define senha nova para o administrador de uma empresa. Não abre os
  dados das empresas.
- Esqueceu a senha geral: `python -m scripts.rodar_local --nova-senha-geral`.

## O que faz
Cadastro do sindicato separado das CCTs (um sindicato pode ter várias). A CCT também pode ser
cadastrada manualmente, sem PDF (fica sem texto de cláusulas e sem termo aditivo; os valores são
alterados em "Editar dados"). CCT importada de PDF
(padrão Sistema Mediador, com texto selecionável), revisão antes de salvar, painel por CCT, consulta de cláusulas em outra janela, contratos vinculados e login.
Módulo de municípios (importação do IBGE e vínculo automático) e consulta de benefícios e contribuições.

## Atualizar sem perder dados
Pare o servidor, copie `gsv2.db`, `central.db` e a pasta `empresas` como backup, substitua os arquivos
do projeto e rode de novo.
O PDF é lido em memória e não é armazenado.

## Segunda leitura com IA (teste, opcional)
Na revisão da CCT, o botão "Pedir segunda leitura (IA)" envia ao Gemini só o texto das cláusulas
que falam em valores (sem preâmbulo, assinaturas nem o PDF; CPF, e-mail e telefone são apagados
antes) e mostra onde a IA discorda da leitura do sistema. Nada é preenchido nem gravado sozinho.
O botão só aparece com a variável `GEMINI_API_KEY` configurada (chave criada no Google AI Studio, no
plano gratuito). `GEMINI_MODELO` troca o modelo (padrão `gemini-flash-latest`). Se ele
demorar, estiver indisponível ou sem cota, o sistema tenta o modelo reserva (`GEMINI_MODELO_RESERVA`,
padrão `gemini-3.5-flash-lite`, também gratuito). No plano gratuito o
Google pode usar o conteúdo enviado para melhorar os produtos dele, e há limite de pedidos por dia.

## Testes
    pip install -r requirements-dev.txt
    python -m pytest

## Usuários
O administrador inclui usuários em "Usuários", com somente leitura ou leitura e edição, e pode
inativar, excluir ou redefinir senhas. Cada pessoa troca a própria senha em "Minha senha".

## Mês do desconto
Na revisão e na edição da CCT os meses são marcados em uma lista. O 13º tem coluna própria: Sim ou
Não e, se Sim, 1ª parcela, 2ª parcela ou as duas. Texto antigo que fala em 13º sem dizer a parcela vale para as duas até a CCT ser ajustada.
Texto sem mês reconhecido é mantido como está.

## Contratos e relatórios
Cada contrato segue uma ou mais CCTs escolhidas. Quando uma CCT é substituída, o sistema avisa e a
troca só acontece ao clicar em "Usar a CCT nova". O menu "Relatórios" reúne os relatórios.

## Postos e municípios
Em cada contrato, "Postos e municípios" importa uma planilha .xlsx com as colunas Cidade e UF (e, se
houver, Prefixo, Dependência, Tipo e Serviço). Há conferência antes de gravar; importar de novo
substitui os postos do contrato. Quantidades de empregados, abas ocultas, e-mails, telefones, CNPJs e
endereços não são importados. Importe antes a base do IBGE em "Municípios" para conferir os nomes.
No cadastro de um contrato novo a planilha já pode ser anexada: o contrato só é criado na confirmação.
Para município sem correspondência, "Vincular manualmente" indica a CCT só para aquele contrato, sem
alterar a base territorial dela.

## Folha do mês, reajuste e histórico
Em "Relatórios": conferência da folha do mês, postos por contrato e comparativo de reajuste. O "Histórico",
visível ao administrador, registra quem alterou o quê a partir desta versão.

## Ficha do contrato, busca e configurações
Cada contrato tem uma ficha com CCTs, postos, folha do mês e pendências; aceita número, cliente,
início e fim. A folha de cada mês pode ser marcada como conferida, e o sistema avisa se os itens
mudarem depois. "Buscar em tudo", no menu, procura em sindicatos, CCTs, contratos, postos,
municípios e títulos de cláusulas. Em "Configurações" (administrador): prazo dos alertas, nome e logotipo nos relatórios, tipos de benefício e uma pasta extra para as cópias.

## Aparência
Cada usuário escolhe tema claro ou escuro, letra normal ou grande e duas cores; a escolha fica gravada na conta dele.

## Várias CCTs no mesmo sindicato
Cada CCT tem um apelido obrigatório, mostrado junto do número de registro. Na renovação, repita o nome: a CCT vencida passa a "Substituída"
e sai dos alertas e consultas.

## Buscar CCTs novas (base aberta do Mediador)
Em Sindicatos, "Buscar CCTs novas" baixa os arquivos mensais da base aberta do Mediador publicada pelo
Ministério (dados.gov.br, conjunto "Sistema Mediador"), um mês por vez, e guarda só o que é dos CNPJs dos
sindicatos cadastrados. A busca roda em segundo plano e o resultado fica por um dia. Cada achado é ligado à
CCT cadastrada pelo par de sindicatos (laboral e patronal); sem as partes guardadas, por municípios e
categoria. "Revisar" abre a mesma revisão do PDF (Atualizar CCT, termo aditivo ou CCT nova). Limites: os
arquivos ficam numa pasta OneDrive do Ministério, que pode mudar de endereço; as cláusulas vêm sem número
(a ordem segue os grupos do Mediador); há meses sem a coluna do tipo do documento.

## Limites atuais
- Relatórios são exportados em CSV (abre no Excel) ou impressos em PDF pelo navegador.
- Leitor calibrado com 4 CCTs de asseio e conservação (SP, MG, RS). Sempre revisar.
- Um administrador por empresa (o primeiro usuário), que cadastra os demais com leitura ou edição.
  Se ele esquecer a senha, o administrador geral define uma nova.
- Empresas não podem ser excluídas, apenas inativadas.
- Exclusão é definitiva (com confirmação); contratos também podem ser inativados.
- Termo aditivo: conferido com um único PDF real (SIEMACO SP 2025); outros modelos podem exigir ajuste. Não há como desfazer um aditivo salvo. O PPR não é lido como benefício.
- PostgreSQL: testado somente no CI; ainda não há banco publicado.
- CNPJ alfanumérico ainda não é aceito.

## Publicação
`render.yaml` descreve um serviço novo. `DATABASE_URL` aponta para o banco central; ao cadastrar uma
empresa o sistema cria nele um banco `gsv2_emp_<cnpj>`, então o usuário do banco precisa poder criar
bancos. `ADMIN_USUARIO` e `ADMIN_SENHA` são do administrador geral, usados só no primeiro início.
Não publicar nem criar banco sem aprovação do titular
e sem conferir os limites dos planos gratuitos.
Não versionar PDFs, senhas ou o arquivo do banco.

## Vários acessos ao mesmo tempo
Cada processo guarda até 4 conexões abertas por banco para reaproveitar (conferidas com `SELECT 1`
antes do uso e fechadas após 4 minutos paradas). Para atender mais pessoas, defina no Render a
variável `WEB_CONCURRENCY` com o número de processos (o uvicorn lê sozinho; sem ela, roda 1). Cada
processo usa cerca de 60 MB parado, mais a leitura de PDF; no plano gratuito (512 MB) use no máximo 2.
Ao abrir, um processo prepara os bancos por vez (trava do PostgreSQL), para não haver erro de tabela
criada em dobro. O limite de tentativas de login vale por processo.

## Exportar e importar sindicatos entre empresas
Em Sindicatos, "Exportar / importar" (quem tem leitura e edição). Marque os sindicatos e baixe o arquivo
(.json) com o cadastro e todas as CCTs de cada um: cláusulas, funções, benefícios, contribuições, base
territorial, termos aditivos e histórico. Contratos e postos não vão. Na outra empresa, envie o arquivo,
confira e marque o que importar. Sindicato já cadastrado (mesmo CNPJ) não é duplicado: entram só as CCTs
que faltam. Código Domínio já usado por outro sindicato impede a importação daquele cadastro.
