# Gestor Sindical V2

Sistema separado do anterior (repositório e banco próprios, começa vazio).

## Usar no próprio computador
Requer Python 3.12 ou mais novo. Na pasta do projeto:

    pip install -r requirements.txt
    python -m scripts.rodar_local

Abra http://localhost:8000. Na primeira vez o terminal pede usuário e senha.
Os dados ficam no arquivo `gsv2.db`. A cada início o sistema copia esse arquivo para `backups/`
(mantém as 30 cópias mais recentes). O administrador também baixa uma cópia em "Cópia de segurança";
guarde-a fora do computador. A cópia contém as senhas codificadas.

## O que faz
Cadastro do sindicato separado das CCTs (um sindicato pode ter várias). CCT importada de PDF
(padrão Sistema Mediador, com texto selecionável), revisão antes de salvar, painel por CCT, consulta de cláusulas em outra janela, contratos vinculados e login.
Módulo de municípios (importação do IBGE e vínculo automático) e consulta de benefícios e contribuições.

## Atualizar sem perder dados
Pare o servidor, copie `gsv2.db` como backup, substitua os arquivos do projeto e rode de novo.
O PDF é lido em memória e não é armazenado.

## Testes
    pip install -r requirements-dev.txt
    python -m pytest

## Usuários
O administrador inclui usuários em "Usuários", com somente leitura ou leitura e edição, e pode
inativar, excluir ou redefinir senhas. Cada pessoa troca a própria senha em "Minha senha".

## Contratos e relatórios
Cada contrato segue uma ou mais CCTs escolhidas. Quando uma CCT é substituída, o sistema avisa e a
troca só acontece ao clicar em "Usar a CCT nova". O menu "Relatórios" reúne os relatórios.

## Postos e empregados
Em cada contrato, "Postos e empregados" importa uma planilha .xlsx com Cidade, UF e quantidades por
carga horária. Há conferência antes de gravar; importar de novo substitui o quadro do contrato.
Abas ocultas, e-mails, telefones, CNPJs e endereços não são importados. Importe antes a base do IBGE
em "Municípios" para conferir os nomes.

## Folha do mês, reajuste e histórico
Em "Relatórios": conferência da folha do mês, quadro por contrato, estimativa de benefícios
(aproximada, sem descontos nem proporção por jornada) e comparativo de reajuste. O "Histórico",
visível ao administrador, registra quem alterou o quê a partir desta versão.

## Ficha do contrato, busca e configurações
Cada contrato tem uma ficha com CCTs, postos, folha do mês e pendências; aceita número, cliente,
início e fim. A folha de cada mês pode ser marcada como conferida, e o sistema avisa se os itens
mudarem depois. "Buscar em tudo", no menu, procura em sindicatos, CCTs, contratos, postos,
municípios e títulos de cláusulas. Em "Configurações" (administrador): prazo dos alertas, dias de
vale, nome e logotipo nos relatórios, tipos de benefício e uma pasta extra para as cópias.

## Aparência
Cada usuário escolhe tema claro ou escuro, letra normal ou grande e duas cores; a escolha fica gravada na conta dele.

## Várias CCTs no mesmo sindicato
Cada CCT tem um apelido obrigatório, mostrado junto do número de registro. Na renovação, repita o nome: a CCT vencida passa a "Substituída"
e sai dos alertas e consultas.

## Limites atuais
- Relatórios são exportados em CSV (abre no Excel) ou impressos em PDF pelo navegador.
- Leitor calibrado com 4 CCTs de asseio e conservação (SP, MG, RS). Sempre revisar.
- Um único administrador (o primeiro usuário), que cadastra os demais com leitura ou edição. Se ele
  esquecer a senha, não há recuperação pela tela.
- Exclusão é definitiva (com confirmação); contratos também podem ser inativados.
- Termo aditivo: conferido com um único PDF real (SIEMACO SP 2025); outros modelos podem exigir ajuste. Não há como desfazer um aditivo salvo. O PPR não é lido como benefício.
- PostgreSQL: testado somente no CI; ainda não há banco publicado.
- CNPJ alfanumérico ainda não é aceito.

## Publicação
`render.yaml` descreve um serviço novo. Não publicar nem criar banco sem aprovação do titular
e sem conferir os limites dos planos gratuitos.
Não versionar PDFs, senhas ou o arquivo do banco.
