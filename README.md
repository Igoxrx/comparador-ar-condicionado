# Comparador de Ar-Condicionado

Script em Python que busca o preço de aparelhos de ar-condicionado em várias lojas e sites de promoção, cruza com a eficiência oficial do Inmetro e gera um relatório HTML com os melhores negócios. Também pode rodar sozinho e mandar um aviso no celular quando aparece um preço bom.

## Fontes

| Fonte | Como busca |
|---|---|
| Zoom e Buscapé | página de busca (juntam Magalu, Casas Bahia, Americanas, Fast Shop e outras) |
| Amazon | página de busca |
| Pelando | promoções postadas por usuários; as encerradas ficam escondidas |
| Mercado Livre | API oficial, pelo catálogo de produtos |
| Telegram | busca pública dos canais de promoção (`t.me/s/<canal>?q=...`) |
| Inmetro (PBE) | API pública: eficiência (IDRS), classe e consumo anual de cada modelo |

## O que o relatório mostra

- Cada aparelho com o menor preço encontrado e o link da loja.
- A eficiência do Inmetro, mesmo quando o anúncio não traz o código do modelo (ela é herdada da linha do produto quando não há dúvida).
- Marcas separadas em recomendadas, cuidado e evitar.
- Histórico de preço: ▼/▲ em relação à última busca e o menor preço já visto.
- Preços suspeitos (baixos demais) e posts antigos ficam marcados ou escondidos.

## Instalar e usar

Precisa só do Python 3, sem bibliotecas extras.

```powershell
python comparador.py
```

Ou dois cliques em `rodar.bat`. O resultado abre no navegador (`relatorio.html`).

Para ligar o Mercado Livre, copie `.env.example` para `.env` e preencha com os dados de um app criado no [DevCenter do Mercado Livre](https://developers.mercadolivre.com.br/devcenter).

## Aviso automático

```powershell
python comparador.py --sem-abrir --avisar
```

Com o Agendador de Tarefas rodando isso a cada 10 minutos, o script manda uma notificação pelo [ntfy](https://ntfy.sh) quando um aparelho recomendado fica abaixo do preço-alvo. O preço-alvo já conta o total no cartão com frete.

Antes de avisar, ele abre a página do produto para confirmar que a oferta existe. Na Amazon, também confere se há o botão "Adicionar ao carrinho" e se o vendedor não é internacional. O mesmo preço não é avisado duas vezes.

## Ajustes (`config.json`)

- `btu`: potência procurada.
- `buscas`: termos pesquisados em cada fonte.
- `marcas` e `linhas`: classificação das marcas e das linhas de produto.
- `canais_telegram`: canais de promoção consultados.
- `aviso_preco`, `aviso_urgente`, `aviso_frete_por_loja`: regras do aviso automático.

## Tecnologias

Python (biblioteca padrão), scraping de HTML, API do Mercado Livre (OAuth), API do PBE/Inmetro, ntfy.
