# Gestor Sindical V2

Sistema separado do anterior (repositório e banco próprios, começa vazio).

## Usar no próprio computador
Requer Python 3.12 ou mais novo. Na pasta do projeto:

    pip install -r requirements.txt
    python -m scripts.rodar_local

Abra http://localhost:8000. Na primeira vez o terminal pede usuário e senha.
Os dados ficam no arquivo `gsv2.db`; faça cópia dele como backup.

## O que faz
Cadastro por CCT em PDF (padrão Sistema Mediador, com texto selecionável), revisão antes de salvar,
painel do sindicato, consulta de cláusulas em outra janela, contratos vinculados e login.
O PDF é lido em memória e não é armazenado.

## Testes
    pip install -r requirements-dev.txt
    python -m pytest

## Limites atuais
- Leitor calibrado com 4 CCTs de asseio e conservação (SP, MG, RS). Sempre revisar.
- Um perfil de usuário (o primeiro administrador); sem tela de usuários nem troca de senha.
- Não há exclusão de sindicatos, convenções ou contratos.
- PostgreSQL: previsto no código e no CI, ainda não executado.
- CNPJ alfanumérico ainda não é aceito.

## Publicação
`render.yaml` descreve um serviço novo. Não publicar nem criar banco sem aprovação do titular
e sem conferir os limites dos planos gratuitos.
Não versionar PDFs, senhas ou o arquivo do banco.
