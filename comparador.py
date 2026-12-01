"""Comparador de ar-condicionado.

Busca preços no Zoom, Buscapé, Amazon, Pelando e Mercado Livre (API oficial),
filtra pelos critérios do config.json e gera relatorio.html.

Uso:
    python comparador.py            # busca e abre o relatório
    python comparador.py --sem-abrir
"""

import argparse
import gzip
import html
import json
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path

PASTA = Path(__file__).resolve().parent
CONFIG = PASTA / "config.json"
HISTORICO = PASTA / "historico.json"
RELATORIO = PASTA / "relatorio.html"
ENV = PASTA / ".env"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9",
    "Accept-Encoding": "gzip",
}

if sys.stdout:  # com pythonw (Agendador) não existe stdout
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
else:
    sys.stdout = sys.stderr = open(PASTA / "comparador.log", "a", encoding="utf-8")

AVISADOS = PASTA / "avisados.json"
CANDIDATOS = PASTA / "candidatos.jsonl"
VIGIA_ENV = PASTA.parent / "Vigia-Cupons" / ".env"  # o mesmo tópico do ntfy do vigia de cupons


# ---------------------------------------------------------------- utilidades

def baixar(url, dados=None, headers=None, timeout=25):
    h = dict(HEADERS)
    h.update(headers or {})
    req = urllib.request.Request(url, data=dados, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        corpo = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            corpo = gzip.decompress(corpo)
        return corpo.decode("utf-8", "replace")


def preco_br(texto):
    """'R$ 2.069,10' -> 2069.10"""
    if texto is None:
        return None
    t = re.sub(r"[^\d,\.]", "", str(texto))
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") == 1 and len(t.split(".")[1]) == 3:
        t = t.replace(".", "")  # "1.852" = mil oitocentos e cinquenta e dois
    try:
        return float(t)
    except ValueError:
        return None


def ler_env():
    env = {}
    if ENV.exists():
        for linha in ENV.read_text(encoding="utf-8").splitlines():
            if "=" in linha and not linha.strip().startswith("#"):
                k, v = linha.split("=", 1)
                env[k.strip()] = v.strip().strip('"')
    return env


def item(fonte, titulo, preco, loja, url, extra=None, nota=None, n_avaliacoes=None, condensadora=None):
    return {
        "condensadora": condensadora,  # (largura, profundidade) em cm, quando a fonte informa
        "fonte": fonte,
        "titulo": html.unescape(re.sub(r"\s+", " ", titulo or "")).strip(),
        "preco": preco,
        "loja": loja or "",
        "url": url,
        "extra": extra or "",
        "nota": nota,  # 0 a 5; None quando a fonte não informa
        "n_avaliacoes": n_avaliacoes,
        "idade_dias": None,  # dias desde a postagem (Pelando/Telegram); None quando é preço da loja
    }


# ------------------------------------------------------------------- fontes

def fonte_zoom_buscape(dominio, nome, busca, paginas, pausa):
    resultados = []
    for pagina in range(1, paginas + 1):
        url = f"https://www.{dominio}/search?q={urllib.parse.quote(busca)}"
        if pagina > 1:
            url += f"&page={pagina}"
        h = baixar(url)
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
        if not m:
            raise RuntimeError("página sem __NEXT_DATA__ (layout mudou ou bloqueio)")
        dados = json.loads(m.group(1))
        hits = dados["props"]["initialReduxState"]["hits"]["hits"]
        for x in hits:
            lojas = x.get("storeCount") or 0
            melhor = (x.get("bestOffer") or {}).get("merchantName", "")
            loja = melhor + (f" (+{lojas - 1} lojas)" if lojas > 1 else "")
            link = x.get("url") or ""
            if link.startswith("/"):
                link = f"https://www.{dominio}{link}"
            resultados.append(item(nome, x.get("name"), x.get("price"), loja, link))
        if not hits:
            break
        time.sleep(pausa)
    return resultados


def fonte_amazon(busca, paginas, pausa):
    resultados = []
    for pagina in range(1, paginas + 1):
        url = f"https://www.amazon.com.br/s?k={urllib.parse.quote_plus(busca)}&page={pagina}"
        for tentativa in range(3):  # a Amazon às vezes devolve a página de robô; tentar de novo costuma passar
            h = baixar(url)
            blocos = re.split(r'(?=<div[^>]*data-component-type="s-search-result")', h)[1:]
            if blocos:
                break
            time.sleep(5 * (tentativa + 1))
        if not blocos:
            if pagina == 1:
                raise RuntimeError("nenhum resultado (a Amazon pode ter bloqueado)")
            break
        for b in blocos:
            asin = re.search(r'data-asin="([^"]+)"', b)
            titulo = re.search(r'<h2[^>]*aria-label="([^"]*)"', b) or re.search(
                r"<h2[^>]*>.*?<span[^>]*>([^<]*)</span>", b, re.S)
            preco = re.search(r'<span class="a-offscreen">([^<]*)</span>', b)
            if not (asin and titulo and preco):
                continue
            t = re.sub(r"^An[uú]ncio patrocinado\s*[–-]\s*", "", html.unescape(titulo.group(1)))
            nota = re.search(r'<span class="a-icon-alt">([\d,]+) de 5', b)
            qtd = re.search(r'aria-label="([\d\.]+) classifica', b)
            resultados.append(item("Amazon", t, preco_br(preco.group(1)), "Amazon",
                                   f"https://www.amazon.com.br/dp/{asin.group(1)}",
                                   nota=preco_br(nota.group(1)) if nota else None,
                                   n_avaliacoes=int(qtd.group(1).replace(".", "")) if qtd else None))
        time.sleep(pausa)
    return resultados


def fonte_pelando(busca, pausa):
    url = f"https://www.pelando.com.br/busca/{urllib.parse.quote(busca.replace(' ', '-'))}"
    h = baixar(url)
    resultados = []
    cards = re.split(r'(?=<h3 class="_title_)', h)[1:]
    for c in cards:
        a = re.search(r'<a href="([^"]+)"[^>]*data-inactive="(\w+)"[^>]*>([^<]+)</a>', c)
        if not a:
            continue
        loja = re.search(r"Vendido por </span><a[^>]*>([^<]+)</a>", c)
        preco = re.search(r"<small>R\$</small>([\d\.,]+)", c)
        quando = re.search(r"#Clock\"></use></svg></i>([^<]+)</div>", c)
        inativa = a.group(2) == "true"
        q = quando.group(1).strip() if quando else ""
        postada = (f"postada há {q}" if q[:1].isdigit() else f"postada {q}") if q else ""
        extra = ("encerrada · " if inativa else "") + postada
        novo = item("Pelando", a.group(3), preco_br(preco.group(1)) if preco else None,
                    loja.group(1) if loja else "", a.group(1), extra)
        d = re.match(r"(\d+)\s*(d|sem|m[eê]s)", q)  # "5 dias", "2 sem", "1 mês"; horas/minutos = 0
        novo["idade_dias"] = (int(d.group(1)) * {"d": 1, "sem": 7}.get(d.group(2), 30)) if d else 0
        resultados.append(novo)
    time.sleep(pausa)
    return resultados


LOJAS_POR_LINK = [("meli.la", "Mercado Livre"), ("mercadolivre", "Mercado Livre"), ("amzn", "Amazon"),
                  ("amazon", "Amazon"), ("shopee", "Shopee"), ("magalu", "Magalu"), ("aliexpress", "AliExpress"),
                  ("casasbahia", "Casas Bahia"), ("kabum", "KaBuM!"), ("americanas", "Americanas")]


def fonte_telegram(canais, pausa, dias_max=30):
    """Lê a busca pública de canais de promoção (t.me/s/<canal>?q=...) sem login."""
    resultados = []
    agora = datetime.now().astimezone()
    for canal in canais:
        h = baixar(f"https://t.me/s/{canal}?q={urllib.parse.quote('ar condicionado')}")
        for m in re.split(r'(?=<div class="tgme_widget_message_wrap)', h)[1:]:
            post = re.search(r'data-post="([^"]+)"', m)
            quando = re.search(r'<time datetime="([^"]+)"', m)
            corpo = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', m, re.S)
            if not (post and corpo):
                continue
            data = datetime.fromisoformat(quando.group(1)) if quando else None
            idade = (agora - data).days if data else 0
            if idade > dias_max:
                continue
            texto = re.sub(r"<br\s*/?>", "\n", corpo.group(1))
            texto = html.unescape(re.sub(r"<(?!a )[^>]+>", "", texto))
            titulo, preco_pendente = "", None
            for linha in texto.split("\n"):
                link = re.search(r'<a href="(https?://[^"]+)"', linha)
                limpa = re.sub(r"<[^>]+>", "", linha).strip()
                if re.search(r"ar[- ]?condicionado|split", limpa, re.I) and not re.search(r"\bpor\b", limpa, re.I):
                    junto = re.search(r"^(.*?)\s+-\s+R\$\s*([\d\.]+(?:,\d{1,2})?)", limpa)  # "Nome - R$1618"
                    if junto:
                        titulo = junto.group(1)
                        preco_pendente = (preco_br(junto.group(2)), titulo)
                    else:
                        titulo = limpa
                    continue
                p = re.search(r"(?:\bpor\b|R\$)\s*(?:R\$\s*)?([\d\.]+(?:,\d{1,2})?)", limpa, re.I)
                if p and titulo and "cupom" not in limpa.lower():
                    variante = limpa.split("-")[0].strip() if re.search(r"btu", limpa, re.I) else ""
                    preco_pendente = (preco_br(p.group(1)), f"{titulo} {variante}".strip())
                if link and preco_pendente:
                    url = link.group(1)
                    loja = next((n for k, n in LOJAS_POR_LINK if k in url), "link de afiliado")
                    extra = f"postada em {data:%d/%m} no canal {canal}" if data else f"canal {canal}"
                    novo = item("Telegram", preco_pendente[1], preco_pendente[0], loja,
                                f"https://t.me/{post.group(1)}", extra)
                    novo["idade_dias"] = idade
                    resultados.append(novo)
                    preco_pendente = None
        time.sleep(pausa)
    return resultados


ML_VENDAS_MINIMAS = 50
_vendas_cache = {}


def vendas_ml(seller_id, h):
    """Total histórico de vendas do vendedor no ML (0 se a API não disser)."""
    if seller_id not in _vendas_cache:
        try:
            u = json.loads(baixar(f"https://api.mercadolibre.com/users/{seller_id}", headers=h))
            _vendas_cache[seller_id] = ((u.get("seller_reputation") or {}).get("transactions") or {}).get("total") or 0
        except Exception:
            _vendas_cache[seller_id] = 0
    return _vendas_cache[seller_id]


def fonte_mercadolivre(busca, paginas, pausa, env):
    cid, secret = env.get("ML_CLIENT_ID"), env.get("ML_CLIENT_SECRET")
    if not (cid and secret):
        raise RuntimeError("falta ML_CLIENT_ID / ML_CLIENT_SECRET no arquivo .env")
    corpo = urllib.parse.urlencode({
        "grant_type": "client_credentials", "client_id": cid, "client_secret": secret,
    }).encode()
    token = json.loads(baixar("https://api.mercadolibre.com/oauth/token", dados=corpo, headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}))["access_token"]
    # A busca geral (/sites/MLB/search) é fechada para apps; o catálogo (/products/search) é aberto.
    # Para cada produto do catálogo, /products/{id}/items traz as ofertas ativas com preço.
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    resultados = []
    for pagina in range(paginas):
        url = ("https://api.mercadolibre.com/products/search?status=active&site_id=MLB"
               f"&domain_id=MLB-AIR_CONDITIONERS&q={urllib.parse.quote(busca)}&limit=40&offset={pagina * 40}")
        produtos = json.loads(baixar(url, headers=h)).get("results", [])
        if not produtos:
            break
        for p in produtos:
            try:
                ofertas = json.loads(baixar(
                    f"https://api.mercadolibre.com/products/{p['id']}/items?limit=50", headers=h)).get("results", [])
            except urllib.error.HTTPError:
                continue  # produto sem oferta ativa
            # "Entrega a combinar" (mode not_specified) e envio internacional ficam de fora:
            # é assim que aparecem as ofertas-isca (ex.: Midea a R$1.500 de vendedor com 0 vendas)
            ofertas = [o for o in ofertas if o.get("price") and o.get("condition") == "new"
                       and (o.get("shipping") or {}).get("mode") not in (None, "not_specified")
                       and o.get("international_delivery_mode") in (None, "none")]
            melhor = None
            for o in sorted(ofertas, key=lambda o: o["price"]):
                if o.get("official_store_id") or vendas_ml(o["seller_id"], h) >= ML_VENDAS_MINIMAS:
                    melhor = o
                    break
            if not melhor:
                continue
            atributos = {a.get("id"): a.get("value_name") for a in p.get("attributes", [])}
            titulo = p.get("name", "")
            modelo = atributos.get("MODEL") or ""
            if modelo and modelo.lower() not in titulo.lower():
                titulo += f" {modelo}"
            loja = "Loja oficial" if melhor.get("official_store_id") else "vendedor do ML"
            if len(ofertas) > 1:
                loja += f" (+{len(ofertas) - 1} ofertas)"
            larg, prof = preco_br(atributos.get("OUTDOOR_UNIT_WIDTH")), preco_br(atributos.get("OUTDOOR_UNIT_DEPTH"))
            resultados.append(item("Mercado Livre", titulo, melhor["price"], loja,
                                   f"https://www.mercadolivre.com.br/p/{p['id']}",
                                   condensadora=(larg, prof) if larg and prof else None))
            time.sleep(0.2)
        time.sleep(pausa)
    return resultados


# ------------------------------------------------------------------ Inmetro

INMETRO_CACHE = PASTA / "inmetro.json"
INMETRO_API = "https://pbe.inmetro.gov.br/integracao/api"
PROGRAMA_AR = 166  # "Condicionadores de ar" no PBE


def normalizar_codigo(c):
    return re.sub(r"[^A-Z0-9]", "", (c or "").upper())


def carregar_inmetro(dias_validade=7):
    """Baixa a tabela do PBE (Inmetro) uma vez por semana e guarda em inmetro.json."""
    if INMETRO_CACHE.exists():
        cache = json.loads(INMETRO_CACHE.read_text(encoding="utf-8"))
        idade = (datetime.now() - datetime.fromisoformat(cache["baixado_em"])).days
        if idade < dias_validade:
            return cache["registros"]
    atributos = json.loads(baixar(f"{INMETRO_API}/atributos/{PROGRAMA_AR}", headers={"Accept": "application/json"}))
    opcoes = {}
    for a in atributos:
        for v in ((a.get("opcao") or {}).get("valores") or []):
            opcoes[str(v["id"])] = v["descricao"]
    registros, pagina = [], 0
    while True:
        dados = json.loads(baixar(
            f"{INMETRO_API}/itens/buscar?page={pagina}&size=2000&sort=marca,ASC",
            dados=json.dumps({"idPrograma": PROGRAMA_AR}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json"}))
        for x in dados["content"]:
            a = x["atributos"]
            if "471" not in a:  # só o regime novo tem IDRS
                continue
            codigos = [a.get("448"), a.get("449")] + re.split(r"[/+]", x.get("nomeModelo") or "")
            registros.append({
                "marca": x.get("nomeMarca"), "modelo": x.get("nomeModelo"),
                "codigos": sorted({normalizar_codigo(c) for c in codigos if len(normalizar_codigo(c)) >= 6}),
                "btu": a.get("457"), "idrs": preco_br(a.get("471")), "kwh_ano": preco_br(a.get("472")),
                "classe": opcoes.get(str(a.get("474")), ""), "funcao": opcoes.get(str(a.get("451")), ""),
                "status": x.get("status"),
            })
        if dados.get("last", True):
            break
        pagina += 1
        time.sleep(1)
    INMETRO_CACHE.write_text(json.dumps({"baixado_em": datetime.now().isoformat(timespec="seconds"),
                                         "registros": registros}, ensure_ascii=False), encoding="utf-8")
    return registros


def casar_inmetro(lista, registros):
    indice = {}
    for r in registros:
        for c in r["codigos"]:
            indice.setdefault(c, r)
    for it in lista:
        it["inmetro"] = None
        for cod in (normalizar_codigo(c) for c in it["modelo"].split(" / ") if c):
            if len(cod) < 6:
                continue
            achado = indice.get(cod)
            if not achado:  # anúncio às vezes tem sufixo a mais/a menos (ex.: "-INV", "E")
                achado = next((r for c, r in indice.items()
                               if len(c) >= 7 and (cod.startswith(c) or c.startswith(cod))), None)
            if achado:
                it["inmetro"] = achado
                break
        if it["inmetro"] and it["inmetro"]["idrs"] and it["inmetro"]["idrs"] < 7:
            it["alertas"].append(f"IDRS {it['inmetro']['idrs']:.2f} (abaixo de 7)")


def detectar_linha(titulo, linhas):
    t = re.sub(r"[\s\-]+", " ", titulo.lower())
    return next((l for l in sorted(linhas, key=len, reverse=True) if l in t), "")


def inmetro_pela_linha(lista, linhas):
    """Anúncio sem código de modelo herda o IDRS de outro anúncio da mesma marca e linha
    (ex.: "Midea AI Ecomaster"), só quando todos os anúncios casados dessa linha concordam."""
    grupos = {}
    for it in lista:
        it["linha"] = detectar_linha(it["titulo"], linhas)
        if it["inmetro"] and it["linha"]:
            grupos.setdefault((it["marca"], it["linha"], it["quente_frio"]), []).append(it["inmetro"])
    herdados = 0
    for it in lista:
        regs = grupos.get((it["marca"], it["linha"], it["quente_frio"]))
        if it["inmetro"] or not regs:
            continue
        if len({r["idrs"] for r in regs}) == 1:
            it["inmetro"] = dict(regs[0], estimado=True)
            herdados += 1
            if it["inmetro"]["idrs"] and it["inmetro"]["idrs"] < 7:
                it["alertas"].append(f"IDRS {it['inmetro']['idrs']:.2f} (abaixo de 7)")
    return herdados


# ----------------------------------------------------------- interpretação

def detectar_marca(titulo, marcas_cfg):
    todas = sorted({m for lista in marcas_cfg.values() for m in lista}, key=len, reverse=True)
    t = titulo.lower().replace("britania", "britânia")
    # linhas vendidas sem o nome da marca no título
    for linha, marca in (("prime air", "Britânia"), ("airvolution", "Midea"), ("ecomaster", "Midea")):
        if linha in t and marca in {m for lista in marcas_cfg.values() for m in lista}:
            return marca
    for m in todas:
        if re.search(rf"(?<![a-z]){re.escape(m.lower())}(?![a-z])", t):
            return m
    return ""


def classe_marca(marca, marcas_cfg):
    for classe, lista in marcas_cfg.items():
        if marca in lista:
            return classe
    return "desconhecida"


def detectar_btu(titulo):
    t = titulo.lower()
    m = re.search(r"(\d{1,2})[\.\s]?000\s*btu", t) or re.search(r"(\d{1,2})\s*k\b", t)
    return int(m.group(1)) * 1000 if m else None


def detectar_modelo(titulo):
    codigos = re.findall(r"\b(?=[A-Z0-9\-]*\d)(?=[A-Z0-9\-]*[A-Z])[A-Z0-9][A-Z0-9\-]{6,}\b", titulo.upper())
    codigos = [c for c in codigos if not re.fullmatch(r"\d+BTUS?|R-?32|R-?410A?|\d+V", c)]
    return " / ".join(dict.fromkeys(codigos))


def tipo_aparelho(titulo):
    t = titulo.lower()
    for chave, nome in [("portátil", "portátil"), ("portatil", "portátil"), ("janela", "janela"),
                        ("cassete", "cassete"), ("piso", "piso-teto"), ("multi", "multi split")]:
        if chave in t:
            return nome
    return "hi wall"


def voltagem(titulo):
    t = titulo.lower()
    if "bivolt" in t:
        return "bivolt"
    if re.search(r"\b220\s*v", t):
        return "220V"
    if re.search(r"\b(127|110)\s*v", t):
        return "127V"
    return "?"


def chave(it):
    base = it["modelo"].split(" / ")[0] if it["modelo"] else re.sub(r"[^a-z0-9]", "", it["titulo"].lower())[:60]
    return f'{it["marca"]}|{base}'


def preparar(itens, cfg):
    marcas = cfg["marcas"]
    nota_min = cfg.get("nota_minima", 0)
    saida, descartados = [], {"sem preço": 0, "outro BTU": 0, "não inverter": 0, "não é hi wall": 0,
                              f"nota abaixo de {nota_min:g}": 0}
    for it in itens:
        if not it["preco"]:
            descartados["sem preço"] += 1
            continue
        if it["nota"] is not None and it["nota"] < nota_min:
            descartados[f"nota abaixo de {nota_min:g}"] += 1
            continue
        it["btu"] = detectar_btu(it["titulo"])
        if it["btu"] != cfg["btu"]:
            descartados["outro BTU"] += 1
            continue
        if cfg["so_inverter"] and "inverter" not in it["titulo"].lower():
            descartados["não inverter"] += 1
            continue
        it["tipo"] = tipo_aparelho(it["titulo"])
        if cfg["so_hi_wall"] and it["tipo"] != "hi wall":
            descartados["não é hi wall"] += 1
            continue
        it["marca"] = detectar_marca(it["titulo"], marcas)
        it["classe"] = classe_marca(it["marca"], marcas)
        it["modelo"] = detectar_modelo(it["titulo"])
        it["volt"] = voltagem(it["titulo"])
        it["quente_frio"] = bool(re.search(r"quente", it["titulo"].lower()))
        saida.append(it)

    # junta o mesmo aparelho vindo de fontes diferentes, ficando com o menor preço
    unicos = {}
    for it in saida:
        k = chave(it)
        if k not in unicos:
            it["fontes"] = {it["fonte"]}
            unicos[k] = it
        else:
            atual = unicos[k]
            atual["fontes"].add(it["fonte"])
            nota, qtd = atual["nota"] or it["nota"], atual["n_avaliacoes"] or it["n_avaliacoes"]
            cond = atual["condensadora"] or it["condensadora"]
            # um post velho (provavelmente expirado) nunca vence um preço atual, mesmo sendo menor
            limite = cfg.get("dias_post_valido", 4)
            velho_novo = (it.get("idade_dias") or 0) > limite
            velho_atual = (atual.get("idade_dias") or 0) > limite
            if velho_atual != velho_novo:
                trocar = velho_atual
            else:
                trocar = it["preco"] < atual["preco"]
            if trocar:
                it["fontes"] = atual["fontes"]
                unicos[k] = it
            # guarda a nota e as medidas vindas de qualquer fonte
            unicos[k]["nota"], unicos[k]["n_avaliacoes"], unicos[k]["condensadora"] = nota, qtd, cond
    lista = list(unicos.values())

    # condensadora redonda ("barril"), pelo nome da linha no config.json.
    # As medidas da unidade externa no Mercado Livre são preenchidas pelos vendedores e
    # vêm trocadas ou erradas com frequência, por isso não servem para detectar o formato.
    cr = cfg.get("condensadora_redonda", {})
    redondos_por_modelo = set()
    for it in lista:
        it["redonda"], it["redonda_motivo"] = None, ""
        if any(l in it["titulo"].lower() for l in cr.get("linhas", [])):
            it["redonda"], it["redonda_motivo"] = True, "linha conhecida por condensadora redonda"
        if it["redonda"] and it["modelo"]:
            redondos_por_modelo.update(normalizar_codigo(c) for c in it["modelo"].split(" / ")
                                       if len(normalizar_codigo(c)) >= 9)  # ignora sufixos genéricos
    for it in lista:  # o mesmo código de modelo em outra fonte herda a detecção
        if it["redonda"] is None and it["modelo"] and \
                any(normalizar_codigo(c) in redondos_por_modelo for c in it["modelo"].split(" / ")):
            it["redonda"], it["redonda_motivo"] = True, "mesmo modelo de outra fonte"

    precos = [i["preco"] for i in lista]
    mediana = statistics.median(precos) if precos else 0
    for it in lista:
        alertas = []
        if it["preco"] < cfg["preco_minimo_confiavel"] or it["preco"] < mediana * cfg["fracao_da_mediana_suspeita"]:
            alertas.append("preço suspeito: confira o vendedor")
        if not it["modelo"]:
            alertas.append("sem código do modelo")
        if it["quente_frio"]:
            alertas.append("quente/frio")
        if "encerrada" in it["extra"]:
            alertas.append("promoção encerrada")
        elif (it.get("idade_dias") or 0) > cfg.get("dias_post_valido", 4):
            alertas.append(f"post de {it['idade_dias']} dias: o preço provavelmente já acabou")
        if it["redonda"]:
            alertas.append(f"condensadora redonda ({it['redonda_motivo']})")
        if re.search(r"shopee|aliexpress|shein|temu", it["loja"].lower()):
            alertas.append("marketplace: confira o vendedor")
        it["alertas"] = alertas
        it["encerrada"] = "encerrada" in it["extra"] or (it.get("idade_dias") or 0) > cfg.get("dias_post_valido", 4)
    return lista, descartados, mediana


def aplicar_historico(lista):
    hist = json.loads(HISTORICO.read_text(encoding="utf-8")) if HISTORICO.exists() else {}
    hoje = datetime.now().strftime("%Y-%m-%d %H:%M")
    for it in lista:
        k = chave(it)
        h = hist.get(k)
        if h:
            it["anterior"] = h["ultimo"]
            it["minimo"] = min(h["minimo"], it["preco"])
            it["desde"] = h["primeiro_visto"]
        else:
            it["anterior"], it["minimo"], it["desde"] = None, it["preco"], hoje
        hist[k] = {"titulo": it["titulo"], "ultimo": it["preco"], "minimo": it["minimo"],
                   "primeiro_visto": it["desde"], "visto_em": hoje}
    HISTORICO.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- relatório

def brl(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def texto_inmetro(it):
    r = it.get("inmetro")
    if not r:
        return '<div class="mini">Inmetro: modelo não encontrado</div>'
    cls = "idrs-ok" if (r["idrs"] or 0) >= 7 else "idrs-baixo"
    kwh = f' · {r["kwh_ano"]:.0f} kWh/ano' if r["kwh_ano"] else ""
    est = " (pela linha do produto)" if r.get("estimado") else ""
    return (f'<div class="mini">Inmetro: <b class="{cls}">IDRS {r["idrs"]:.2f}</b>'
            f' · classe {html.escape(r["classe"] or "?")}{kwh}{est}</div>')


def texto_nota(it):
    if it.get("nota") is None:
        return '<div class="mini">sem nota</div>'
    qtd = f' ({it["n_avaliacoes"]} avaliações)' if it.get("n_avaliacoes") else ""
    return f'<div class="mini">★ {it["nota"]:.1f}{qtd}</div>'


def linha_html(it):
    variacao = ""
    if it.get("anterior"):
        dif = it["preco"] - it["anterior"]
        if abs(dif) >= 1:
            cls = "caiu" if dif < 0 else "subiu"
            variacao = f'<div class="{cls}">{"▼" if dif < 0 else "▲"} {brl(abs(dif))}</div>'
    if it.get("minimo") and it["minimo"] < it["preco"] - 1:
        variacao += f'<div class="mini">menor visto: {brl(it["minimo"])}</div>'
    alertas = "".join(f'<span class="alerta">{html.escape(a)}</span>' for a in it["alertas"])
    fontes = ", ".join(sorted(it["fontes"]))
    extra = f'<div class="mini">{html.escape(it["extra"])}</div>' if it["extra"] else ""
    extra += texto_inmetro(it) + texto_nota(it)
    return f"""<tr data-classe="{it['classe']}" data-suspeito="{int(any('suspeito' in a for a in it['alertas']))}" data-encerrada="{int(it['encerrada'])}" data-semnota="{int(it.get('nota') is None)}" data-redonda="{int(bool(it.get('redonda')))}"
 data-preco="{it['preco']:.2f}" data-nota="{it.get('nota') or ''}" data-qtd="{it.get('n_avaliacoes') or ''}"
 data-idrs="{(it.get('inmetro') or {}).get('idrs') or ''}" data-grupo="{ORDEM_CLASSE[it['classe']]}">
<td class="preco">{brl(it['preco'])}{variacao}</td>
<td><a href="{html.escape(it['url'] or '#')}" target="_blank" rel="noopener">{html.escape(it['titulo'])}</a>
<div class="mini">{html.escape(it['modelo'] or '')} · {it['volt']}</div>{extra}{alertas}</td>
<td><span class="marca {it['classe']}">{html.escape(it['marca'] or '?')}</span></td>
<td>{html.escape(it['loja'])}<div class="mini">{fontes}</div></td>
</tr>"""


ORDEM_CLASSE = {"recomendada": 0, "cuidado": 1, "desconhecida": 2, "evitar": 3}


def gerar_relatorio(lista, status, descartados, mediana, cfg):
    lista.sort(key=lambda i: (ORDEM_CLASSE[i["classe"]], i["preco"]))
    melhores = {}
    for it in sorted(lista, key=lambda i: i["preco"]):
        confiavel = not any(("suspeito" in a or "marketplace" in a) for a in it["alertas"]) and not it["redonda"]
        if it["classe"] == "recomendada" and confiavel and not it["encerrada"]:
            melhores.setdefault(it["marca"], it)
    ideais_html = ""
    for mod in cfg.get("modelos_ideais", []):
        ofertas = [i for i in lista
                   if i["marca"] == mod["marca"] and not i["quente_frio"] and not i["encerrada"]
                   and any(c in i["titulo"].lower() for c in mod["contem"])
                   and not any(("suspeito" in a or "marketplace" in a) for a in i["alertas"])
                   and not i["redonda"]]
        ofertas.sort(key=lambda i: i["preco"])
        if ofertas:
            top = ofertas[0]
            outras = "".join(
                f'<li><a href="{html.escape(o["url"])}" target="_blank" rel="noopener">{brl(o["preco"])}</a>'
                f' · {html.escape(o["loja"])}</li>' for o in ofertas[1:4])
            corpo = (f'<a class="grande" href="{html.escape(top["url"])}" target="_blank" rel="noopener">{brl(top["preco"])}</a>'
                     f'<small>{html.escape(top["loja"])} · {html.escape(", ".join(sorted(top["fontes"])))}</small>'
                     f'<small>{html.escape(top["modelo"] or "sem código no anúncio")} · {top["volt"]}</small>'
                     + texto_inmetro(top) + texto_nota(top)
                     + (f'<ul>{outras}</ul>' if outras else ""))
        else:
            corpo = '<small>nenhuma oferta confiável nesta busca</small>'
        ideais_html += f'<div class="ideal"><b>{html.escape(mod["nome"])}</b>{corpo}</div>'
    cards = "".join(
        f'<a class="card" href="{html.escape(i["url"])}" target="_blank" rel="noopener">'
        f'<b>{html.escape(m)}</b><span>{brl(i["preco"])}</span><small>{html.escape(i["loja"])}</small></a>'
        for m, i in sorted(melhores.items(), key=lambda kv: kv[1]["preco"]))
    status_html = " · ".join(
        f'<span class="{ "ok" if s["ok"] else "erro" }" title="{html.escape(s["msg"])}">{n}: {s["msg"]}</span>'
        for n, s in status.items())
    desc = ", ".join(f"{v} {k}" for k, v in descartados.items() if v)
    linhas = "\n".join(linha_html(i) for i in lista)
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    pagina = f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Comparador de ar-condicionado</title>
<style>
:root{{--bg:#f6f7f9;--fg:#1d2228;--mut:#6b7480;--card:#fff;--line:#e3e6ea;--ok:#1f8a4c;--warn:#b36b00;--bad:#c0392b;--acc:#2563eb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#14171b;--fg:#e8eaed;--mut:#9aa3ad;--card:#1d2127;--line:#2c323a;--ok:#4ccb7f;--warn:#f0a83a;--bad:#ff6b5b;--acc:#7aa7ff}}}}
body{{margin:0;font:15px/1.45 system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:1100px;margin:0 auto;padding:20px 16px 60px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:var(--mut);font-size:13px;margin-bottom:16px}}
.sub .ok{{color:var(--ok)}} .sub .erro{{color:var(--bad)}}
.cards{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px;margin:12px 0 20px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;text-decoration:none;color:inherit;display:flex;flex-direction:column}}
.card span{{font-size:18px;font-weight:600;color:var(--ok)}} .card small{{color:var(--mut)}}
.ideais{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin:12px 0 22px}}
.ideal{{background:var(--card);border:2px solid color-mix(in srgb,var(--ok) 45%,var(--line));border-radius:12px;padding:12px 14px;display:flex;flex-direction:column;gap:3px}}
.ideal .grande{{font-size:24px;font-weight:700;color:var(--ok);text-decoration:none}} .ideal small{{color:var(--mut)}}
.ideal ul{{margin:6px 0 0;padding-left:18px;font-size:13px}} .ideal ul a{{color:var(--fg)}}
.idrs-ok{{color:var(--ok)}} .idrs-baixo{{color:var(--bad)}}
.filtros{{display:flex;gap:14px;flex-wrap:wrap;margin:8px 0 10px;font-size:14px}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
td{{padding:9px 10px;border-top:1px solid var(--line);vertical-align:top}}
td a{{color:var(--fg);text-decoration:none}} td a:hover{{color:var(--acc);text-decoration:underline}}
.preco{{white-space:nowrap;font-weight:600}} .mini{{color:var(--mut);font-size:12px;font-weight:400}}
.caiu{{color:var(--ok);font-size:12px}} .subiu{{color:var(--bad);font-size:12px}}
.alerta{{display:inline-block;margin:4px 4px 0 0;padding:1px 7px;border-radius:99px;font-size:11px;background:color-mix(in srgb,var(--warn) 18%,transparent);color:var(--warn)}}
.marca{{padding:2px 8px;border-radius:99px;font-size:12px;white-space:nowrap}}
.recomendada{{background:color-mix(in srgb,var(--ok) 18%,transparent);color:var(--ok)}}
.cuidado,.desconhecida{{background:color-mix(in srgb,var(--warn) 18%,transparent);color:var(--warn)}}
.evitar{{background:color-mix(in srgb,var(--bad) 18%,transparent);color:var(--bad)}}
@media (max-width:640px){{td:nth-child(4){{display:none}}}}
</style></head><body><main>
<h1>Ar-condicionado {cfg['btu']:,} BTUs{' inverter' if cfg['so_inverter'] else ''}</h1>
<div class="sub">Atualizado em {agora} · {len(lista)} aparelhos · mediana {brl(mediana)}<br>{status_html}<br>Fora do filtro: {desc or 'nenhum'}</div>
<h2 style="font-size:16px;margin:0">Os 3 modelos ideais (só frio)</h2>
<div class="ideais">{ideais_html}</div>
<h2 style="font-size:16px;margin:0">Menor preço por marca recomendada</h2>
<div class="cards">{cards or '<span class="mini">nenhuma encontrada</span>'}</div>
<div class="filtros">
<label><input type="checkbox" id="fRec"> só marcas recomendadas</label>
<label><input type="checkbox" id="fSus" checked> esconder preços suspeitos</label>
<label><input type="checkbox" id="fEnc" checked> esconder promoções encerradas</label>
<label><input type="checkbox" id="fNota"> esconder sem nota</label>
<label><input type="checkbox" id="fRed" checked> esconder condensadora redonda</label>
<label>Ordenar por <select id="ordem">
<option value="grupo">marca recomendada, depois preço</option>
<option value="preco">menor preço</option>
<option value="-preco">maior preço</option>
<option value="-nota">melhor nota</option>
<option value="-qtd">mais avaliações</option>
<option value="-idrs">maior IDRS (mais econômico)</option>
</select></label>
</div>
<table><tbody id="tb">{linhas}</tbody></table>
<p class="mini">Confira sempre o código do modelo, o IDRS (7 ou mais), o gás R-32 e a voltagem no anúncio antes de comprar.</p>
</main><script>
const fRec=document.getElementById('fRec'),fSus=document.getElementById('fSus'),fEnc=document.getElementById('fEnc'),fNota=document.getElementById('fNota'),fRed=document.getElementById('fRed');
function filtra(){{for(const tr of document.querySelectorAll('#tb tr')){{
 const esconde=(fRec.checked&&tr.dataset.classe!=='recomendada')||(fSus.checked&&tr.dataset.suspeito==='1')||(fEnc.checked&&tr.dataset.encerrada==='1')||(fNota.checked&&tr.dataset.semnota==='1')||(fRed.checked&&tr.dataset.redonda==='1');
 tr.style.display=esconde?'none':'';}}}}
fRec.onchange=fSus.onchange=fEnc.onchange=fNota.onchange=fRed.onchange=filtra;filtra();
const sel=document.getElementById('ordem'),tb=document.getElementById('tb');
function ordena(){{
 const v=sel.value,desc=v.startsWith('-'),campo=v.replace('-','');
 const num=(tr,c)=>tr.dataset[c]===''?null:parseFloat(tr.dataset[c]);
 const linhas=[...tb.rows].sort((a,b)=>{{
  if(campo==='grupo') return num(a,'grupo')-num(b,'grupo')||num(a,'preco')-num(b,'preco');
  const x=num(a,campo),y=num(b,campo);
  if(x===null&&y===null) return num(a,'preco')-num(b,'preco');
  if(x===null) return 1; if(y===null) return -1;  // sem dado vai para o fim
  return (desc?y-x:x-y)||num(a,'preco')-num(b,'preco');}});
 linhas.forEach(tr=>tb.appendChild(tr));}}
sel.onchange=ordena;
</script></body></html>"""
    RELATORIO.write_text(pagina, encoding="utf-8")


# --------------------------------------------------------------------- main

def conferir_sem_pagina(it):
    # posts (Telegram/Pelando): a idade já é filtrada antes; ML: o preço vem das ofertas ativas da API
    # (a página /p/ mostra a oferta vencedora, que nem sempre é a mais barata)
    return it["preco"], None, it["loja"], None


def conferir_pagina(it):
    """Abre a página do item antes de avisar. Devolve (preço, frete ou None, vendedor, prazo ou None) ou (None, motivo, None, None).

    O preço da busca pode ser de um card sem oferta de verdade (ex.: Amazon "Nenhuma opção de compra
    em destaque"), então só avisa o que a própria página confirma."""
    if it["fonte"] in ("Telegram", "Pelando", "Mercado Livre"):
        return conferir_sem_pagina(it)
    try:
        h = baixar(it["url"])
    except Exception as e:
        return None, f"página não abriu ({e})", None, None
    if it["fonte"] == "Amazon":
        if "captcha" in h.lower() and 'id="add-to-cart-button"' not in h:
            return None, "Amazon pediu captcha", None, None
        if 'id="add-to-cart-button"' not in h:
            return None, "sem oferta em destaque / indisponível", None, None
        if re.search(r"Compra internacional|Vendedor internacional", h):
            return None, "vendedor internacional", None, None
        m = re.search(r'id="corePrice_feature_div".*?class="a-offscreen">([^<]*)<', h, re.S)
        preco = preco_br(m.group(1)) if m else None
        if not preco:
            return None, "preço não achado na página", None, None
        f = re.search(r'data-csa-c-delivery-price="([^"]*)"', h)
        frete = None
        if f:
            frete = 0.0 if re.search(r"gr[aá]t", f.group(1), re.I) else preco_br(f.group(1))
        v = re.search(r"sellerProfileTriggerId'[^>]*>([^<]+)<", h)
        vendedor = html.unescape(v.group(1)).strip() if v else ("Amazon" if "Vendido por Amazon" in h else "")
        t = re.search(r'data-csa-c-delivery-time="([^"]*)"', h)
        prazo = html.unescape(t.group(1)).strip() if t and t.group(1).strip() else None
        return preco, frete, vendedor, prazo
    # Zoom, Buscapé: o preço precisa aparecer na página
    reais, cents = f"{it['preco']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").split(",")
    if not re.search(rf"{re.escape(reais)}(,{cents})?\b|\b{int(it['preco'])}(\.\d+)?\b", h):
        return None, "preço não aparece na página", None, None
    return it["preco"], None, it["loja"], None


MESES = {m: i for i, m in enumerate(["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
                                       "agosto", "setembro", "outubro", "novembro", "dezembro"], 1)}


def ultima_data(prazo, hoje=None):
    """'2 - 4 de Dezembro' -> date(ano, 12, 4); 'amanhã' -> amanhã. None se não entender."""
    hoje = hoje or datetime.now().date()
    t = (prazo or "").lower()
    if "amanhã" in t or "amanha" in t:
        return hoje + timedelta(days=1)
    if "hoje" in t:
        return hoje
    datas = re.findall(r"(\d{1,2}) de ([a-zç]+)", t)
    if not datas or datas[-1][1] not in MESES:
        return None
    dia, mes = int(datas[-1][0]), MESES[datas[-1][1]]
    ano = hoje.year + (1 if mes < hoje.month else 0)
    return date(ano, mes, dia)


def estimar(it, cfg):
    """(cartão, frete, total) estimados: preço x aviso_fator_cartao + aviso_frete_por_loja."""
    fretes = cfg.get("aviso_frete_por_loja", {})
    fatores = cfg.get("aviso_fator_cartao", {})
    # a loja do item (Zoom/Buscapé/Telegram) ou a fonte (Amazon, Mercado Livre)
    loja = next((n for n in (it["loja"], it["fonte"]) if n in fretes), it["loja"] or it["fonte"])
    frete = fretes.get(loja, cfg.get("aviso_frete_estimado", 0))
    cartao = it["preco"] * fatores.get(loja, fatores.get("_padrao", 1))
    return cartao, frete, cartao + frete


def aceitavel(it, cfg):
    """Marca boa, só frio, 220V, condensadora retangular, promoção no ar e preço não suspeito."""
    return not (it["classe"] not in cfg.get("aviso_classes", ["recomendada", "cuidado"]) or it["quente_frio"]
                or it["encerrada"] or it["volt"] == "127V" or it.get("redonda")
                or any(a.startswith("preço suspeito") for a in it["alertas"]))


OFERTAS = PASTA / "ofertas_lojas.json"
LOJAS_CUPOM = {"Mercado Livre": "Mercado Livre", "Amazon": "Amazon", "Magazine Luiza": "Magalu",
               "Magalu": "Magalu", "Shopee": "Shopee"}


def salvar_ofertas(lista, cfg):
    """Grava os aparelhos aceitáveis com preço de loja (não posts) para o Vigia-Cupons aplicar cupons neles.

    loja_cupom é o nome da loja como o vigia usa ("Mercado Livre", "Amazon", "Magalu", "Shopee")."""
    ofertas = []
    for it in lista:
        if it["fonte"] in ("Telegram", "Pelando") or not it.get("preco") or not aceitavel(it, cfg):
            continue
        nome = it["fonte"] if it["fonte"] in ("Amazon", "Mercado Livre") else re.sub(r"\s*\(\+.*", "", it["loja"])
        loja_cupom = next((v for k, v in LOJAS_CUPOM.items() if k.lower() in nome.lower()), None)
        if not loja_cupom:
            continue
        cartao, frete, total = estimar(it, cfg)
        ofertas.append({"titulo": it["titulo"], "marca": it["marca"], "loja_cupom": loja_cupom,
                        "vendedor": it["loja"], "fonte": it["fonte"], "url": it["url"], "preco": it["preco"],
                        "cartao": round(cartao, 2), "frete": frete, "total": round(total, 2)})
    ofertas.sort(key=lambda o: o["total"])
    OFERTAS.write_text(json.dumps({"gerado": datetime.now().isoformat(timespec="minutes"),
                                   "teto": cfg.get("aviso_preco"), "ofertas": ofertas},
                                  ensure_ascii=False, indent=1), encoding="utf-8")


def avisar_precos(lista, cfg):
    """Manda ntfy quando um aparelho aceitável aparece abaixo de aviso_preco (preço do produto, sem frete).

    Avisa de novo o mesmo aparelho só se o preço cair mais."""
    teto = cfg.get("aviso_preco")
    if not teto:
        return
    topico = None
    if VIGIA_ENV.exists():
        for linha in VIGIA_ENV.read_text(encoding="utf-8").splitlines():
            if linha.startswith("NTFY_TOPICO="):
                topico = linha.split("=", 1)[1].strip()
    if not topico:
        print("aviso: sem NTFY_TOPICO no .env do Vigia-Cupons")
        return
    avisados = json.loads(AVISADOS.read_text(encoding="utf-8")) if AVISADOS.exists() else {}
    def estimativa(it):
        return estimar(it, cfg)

    for it in sorted(lista, key=lambda i: estimativa(i)[2]):
        cartao, frete, total = estimativa(it)
        if total > teto:
            break
        if (it.get("idade_dias") or 0) > cfg.get("aviso_post_max_dias", 1):
            continue  # post do Pelando/Telegram velho: o preço provavelmente já acabou
        if not aceitavel(it, cfg):
            continue
        k = chave(it)
        if k in avisados and it["preco"] >= avisados[k]:
            continue
        preco_real, frete_real, vendedor, prazo = conferir_pagina(it)
        if preco_real is None:
            print(f"NÃO AVISADO {brl(it['preco'])} {it['titulo'][:60]}: {frete_real}")
            continue
        if preco_real != it["preco"]:
            print(f"preço na página {brl(preco_real)} (busca dizia {brl(it['preco'])}) {it['titulo'][:60]}")
            it = dict(it, preco=preco_real)
            cartao, frete, total = estimativa(it)
        if frete_real is not None:
            frete = frete_real
            total = cartao + frete
        entrega_ate = cfg.get("aviso_entrega_ate")
        if prazo and entrega_ate:
            fim = ultima_data(prazo)
            if fim and fim > date.fromisoformat(entrega_ate):
                print(f"NÃO AVISADO {brl(it['preco'])} {it['titulo'][:60]}: entrega {prazo}, depois de {entrega_ate}")
                continue
        if total > teto:
            print(f"NÃO AVISADO {brl(it['preco'])} {it['titulo'][:60]}: total conferido {brl(total)} passa do teto")
            continue
        if not cfg.get("aviso_direto", True):
            # o Claude confere frete e preço real antes de avisar (avisar.py do Vigia-Cupons)
            with CANDIDATOS.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"titulo": it["titulo"], "marca": it["marca"], "preco": it["preco"],
                                    "loja": it["loja"], "fonte": it["fonte"], "url": it["url"],
                                    "detectado": datetime.now().strftime("%d/%m %H:%M")},
                                   ensure_ascii=False) + "\n")
            avisados[k] = it["preco"]
            print(f"CANDIDATO {brl(it['preco'])} {it['titulo'][:80]}")
            continue
        corpo = json.dumps({
            "topic": topico, "priority": 5 if total <= cfg.get("aviso_urgente", 0) else 4,
            "title": f"Ar {it['marca']} {brl(it['preco'])} ({it['loja'] or it['fonte']})",
            "message": f"{it['titulo'][:120]}. ~{brl(total)} no cartão com frete "
                       f"(cartão ~{brl(cartao)} + frete {brl(frete) if frete_real is not None else '~' + brl(frete) + ' estimado'})"
                       f"{'; vendido por ' + vendedor if vendedor else ''}. Entrega: {prazo or 'prazo não conferido'}. "
                       f"Página conferida às {datetime.now():%H:%M}.",
            "click": it["url"], "tags": ["snowflake"]}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(
                "https://ntfy.sh", data=corpo, headers={"Content-Type": "application/json"}), timeout=15).read()
            avisados[k] = it["preco"]
            print(f"AVISO {brl(it['preco'])} {it['titulo'][:80]}")
        except Exception as e:
            print(f"aviso falhou ({e})")
    AVISADOS.write_text(json.dumps(avisados, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Comparador de ar-condicionado")
    ap.add_argument("--sem-abrir", action="store_true", help="não abre o relatório no navegador")
    ap.add_argument("--avisar", action="store_true", help="manda ntfy quando o preço fica abaixo de aviso_preco")
    args = ap.parse_args()

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    env = ler_env()
    pag, pausa = cfg["paginas_por_fonte"], cfg["pausa_entre_requisicoes_seg"]
    tarefas = {
        "zoom": lambda b: fonte_zoom_buscape("zoom.com.br", "Zoom", b, pag, pausa),
        "buscape": lambda b: fonte_zoom_buscape("buscape.com.br", "Buscapé", b, pag, pausa),
        "amazon": lambda b: fonte_amazon(b, pag, pausa),
        "pelando": lambda b: fonte_pelando(b, pausa),
        "mercadolivre": lambda b: fonte_mercadolivre(b, pag, pausa, env),
        # o Telegram busca por "ar condicionado" em cada canal, então roda uma vez só
        "telegram": lambda b: fonte_telegram(cfg.get("canais_telegram", []), pausa)
                              if b == cfg["buscas"][0] else [],
    }
    todos, status = [], {}
    for nome, func in tarefas.items():
        if not cfg["fontes"].get(nome):
            continue
        achados, erro = [], None
        for busca in cfg["buscas"]:
            try:
                achados += func(busca)
            except Exception as e:  # uma fonte falhar não derruba as outras
                erro = str(e)[:120]
                if nome == "mercadolivre":
                    break
        status[nome] = {"ok": bool(achados), "msg": f"{len(achados)} resultados" if achados else f"falhou ({erro})"}
        print(f"{nome:13} {status[nome]['msg']}")
        todos += achados

    lista, descartados, mediana = preparar(todos, cfg)
    try:
        registros = carregar_inmetro()
        casar_inmetro(lista, registros)
        casados = sum(1 for i in lista if i["inmetro"])
        herdados = inmetro_pela_linha(lista, cfg.get("linhas", []))
        status["inmetro"] = {"ok": True, "msg": f"IDRS achado para {casados} de {len(lista)}"
                                                + (f" (+{herdados} pela linha do produto)" if herdados else "")}
    except Exception as e:
        for i in lista:
            i.setdefault("inmetro", None)
        status["inmetro"] = {"ok": False, "msg": f"falhou ({str(e)[:100]})"}
    print(f"{'inmetro':13} {status['inmetro']['msg']}")
    aplicar_historico(lista)
    gerar_relatorio(lista, status, descartados, mediana, cfg)
    salvar_ofertas(lista, cfg)
    print(f"\n{len(lista)} aparelhos no relatório: {RELATORIO}")
    if args.avisar:
        print(datetime.now().strftime("%d/%m %H:%M"))
        avisar_precos(lista, cfg)
    if not args.sem_abrir:
        webbrowser.open(RELATORIO.as_uri())


if __name__ == "__main__":
    main()
