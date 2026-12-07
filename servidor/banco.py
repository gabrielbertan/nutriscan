# banco.py  -  NutriScan, passo 4c
# Banco de dados SQLite: guarda as refeições, os alimentos reconhecidos e a tabela de kcal.
# SQLite é um banco de dados inteiro dentro de UM arquivo (dados/nutriscan.db).
# Já vem com o Python (módulo sqlite3): não precisa instalar nada.
#
# Tabelas:
#   refeicoes  -> uma linha por refeição (botão branco)
#   itens      -> uma linha por alimento colocado (botão vermelho), com o que a rede
#                 achou E o que o usuário corrigiu
#   alimentos  -> tabela de kcal por 100 g (valores TACO, editáveis no dashboard)

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from reconhecimento import KCAL_100G, NOMES_PT

ARQUIVO_BANCO = None   # definido por iniciar()


def agora():
    return datetime.now().isoformat(timespec="seconds")


def conectar():
    """Abre uma conexão nova a cada uso. Assim o servidor MQTT e o site
    (que rodam em 'threads' diferentes) nunca disputam a mesma conexão."""
    con = sqlite3.connect(ARQUIVO_BANCO, timeout=10)
    con.row_factory = sqlite3.Row          # cada linha vira algo parecido com um dicionário
    return con


def iniciar(arquivo, eventos_jsonl=None, resultados_jsonl=None):
    """Cria as tabelas (se ainda não existem). Na primeira vez, importa o que
    já estava gravado nos arquivos .jsonl, para o histórico não começar vazio."""
    global ARQUIVO_BANCO
    ARQUIVO_BANCO = Path(arquivo)
    novo = not ARQUIVO_BANCO.exists()
    ARQUIVO_BANCO.parent.mkdir(parents=True, exist_ok=True)
    with conectar() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS refeicoes (
            id      INTEGER PRIMARY KEY,      -- o mesmo número que a balança manda
            inicio  TEXT
        );
        CREATE TABLE IF NOT EXISTS itens (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            refeicao     INTEGER,
            clique       INTEGER,
            classe_rede  TEXT,                -- o que a rede achou (nunca muda)
            confianca    REAL,
            top3         TEXT,                -- JSON: [["beans", 0.9], ...]
            classe       TEXT,                -- classe atual (corrigida ou não); 'outro' = digitado
            nome         TEXT,                -- nome mostrado na tela
            kcal_100g    REAL,
            peso_g       REAL,
            corrigido    INTEGER DEFAULT 0,   -- 1 = o usuário mudou alguma coisa
            removido     INTEGER DEFAULT 0,   -- 1 = removido (fica guardado, só não aparece)
            recorte      TEXT,                -- caminho do recorte, para mostrar e para retreinar
            analisado_em TEXT,
            UNIQUE (refeicao, clique)
        );
        CREATE TABLE IF NOT EXISTS alimentos (
            classe     TEXT PRIMARY KEY,
            nome       TEXT,
            kcal_100g  REAL
        );
        """)
        # Tabela de kcal: só insere os valores padrão se a classe ainda não existe
        # (assim uma edição feita no dashboard não é apagada ao reiniciar).
        for classe, kcal in KCAL_100G.items():
            con.execute("INSERT OR IGNORE INTO alimentos VALUES (?, ?, ?)",
                        (classe, NOMES_PT[classe], kcal))

    if novo:
        importar_jsonl(eventos_jsonl, resultados_jsonl)


def importar_jsonl(eventos_jsonl, resultados_jsonl):
    for arquivo, funcao in [(eventos_jsonl, _importar_evento), (resultados_jsonl, salvar_item)]:
        if arquivo and Path(arquivo).exists():
            for linha in open(arquivo, encoding="utf-8"):
                try:
                    funcao(json.loads(linha))
                except (ValueError, KeyError):
                    pass   # linha estranha: ignora


def _importar_evento(ev):
    if ev.get("acao") == "nova_refeicao":
        nova_refeicao(ev["refeicao"], ev.get("recebido_em"))


# ---------------- Escrita (chamada pelo servidor.py) ----------------
def nova_refeicao(refeicao, inicio=None):
    with conectar() as con:
        con.execute("INSERT OR REPLACE INTO refeicoes VALUES (?, ?)", (refeicao, inicio or agora()))


def kcal_de(classe):
    """kcal/100 g da tabela 'alimentos' (já com as edições do dashboard)."""
    with conectar() as con:
        linha = con.execute("SELECT kcal_100g FROM alimentos WHERE classe = ?", (classe,)).fetchone()
    return linha["kcal_100g"] if linha else 0


def salvar_item(resultado, recorte=None):
    """Grava um resultado do servidor (o mesmo dicionário publicado no MQTT)."""
    ref, clique = resultado["refeicao"], resultado["clique"]
    classe = resultado.get("classe")              # None quando a máscara não achou nada
    with conectar() as con:
        con.execute("INSERT OR IGNORE INTO refeicoes VALUES (?, ?)", (ref, resultado.get("analisado_em")))
        con.execute("""INSERT OR REPLACE INTO itens
            (refeicao, clique, classe_rede, confianca, top3, classe, nome, kcal_100g, peso_g,
             recorte, analisado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ref, clique, classe, resultado.get("confianca", 0), json.dumps(resultado.get("top3", [])),
             classe, NOMES_PT.get(classe, "não identificado"),
             kcal_de(classe) if classe else 0, resultado.get("peso_g", 0),
             recorte or f"refeicao_{ref:04d}/clique_{clique}_recorte.png",
             resultado.get("analisado_em", agora())))


# ---------------- Leitura (chamada pelo site) ----------------
def _item_para_dict(linha):
    d = dict(linha)
    d["top3"] = json.loads(d["top3"] or "[]")
    d["kcal"] = round((d["peso_g"] or 0) * (d["kcal_100g"] or 0) / 100)
    return d


def refeicao(refeicao_id):
    with conectar() as con:
        r = con.execute("SELECT * FROM refeicoes WHERE id = ?", (refeicao_id,)).fetchone()
        if r is None:
            return None
        itens = con.execute("SELECT * FROM itens WHERE refeicao = ? AND removido = 0 ORDER BY clique",
                            (refeicao_id,)).fetchall()
    itens = [_item_para_dict(i) for i in itens]
    return {"id": r["id"], "inicio": r["inicio"], "itens": itens,
            "total_kcal": sum(i["kcal"] for i in itens),
            "total_g": round(sum(i["peso_g"] or 0 for i in itens), 1)}


def refeicao_atual():
    with conectar() as con:
        r = con.execute("SELECT MAX(id) AS id FROM refeicoes").fetchone()
    return refeicao(r["id"]) if r and r["id"] is not None else None


def historico(limite=30):
    with conectar() as con:
        linhas = con.execute("""
            SELECT r.id, r.inicio, COUNT(i.id) AS n_itens,
                   COALESCE(SUM(i.peso_g * i.kcal_100g / 100.0), 0) AS total_kcal,
                   COALESCE(SUM(i.peso_g), 0) AS total_g
            FROM refeicoes r LEFT JOIN itens i ON i.refeicao = r.id AND i.removido = 0
            GROUP BY r.id ORDER BY r.id DESC LIMIT ?""", (limite,)).fetchall()
    lista = []
    for l in linhas:
        r = refeicao(l["id"])   # mesmo cálculo da tela da refeição (soma das kcal já arredondadas)
        lista.append({**dict(l), "total_kcal": r["total_kcal"], "total_g": r["total_g"]})
    return lista


def alimentos():
    with conectar() as con:
        return [dict(l) for l in con.execute("SELECT * FROM alimentos ORDER BY nome")]


# ---------------- Correções (chamadas pelo site) ----------------
def corrigir_item(item_id, classe=None, nome=None, kcal_100g=None):
    """classe = uma das 7 classes  -> usa o nome e as kcal da tabela
       classe = 'outro'            -> usa o nome e as kcal digitados
       só kcal_100g                -> mantém o alimento e troca só as kcal"""
    with conectar() as con:
        item = con.execute("SELECT * FROM itens WHERE id = ?", (item_id,)).fetchone()
        if item is None:
            return False
        novo_nome, nova_classe, novas_kcal = item["nome"], item["classe"], item["kcal_100g"]
        if classe and classe != "outro":
            a = con.execute("SELECT * FROM alimentos WHERE classe = ?", (classe,)).fetchone()
            if a is None:
                return False
            nova_classe, novo_nome, novas_kcal = classe, a["nome"], a["kcal_100g"]
        elif classe == "outro":
            nova_classe, novo_nome = "outro", (nome or "outro").strip()
        if kcal_100g is not None:
            novas_kcal = float(kcal_100g)
        con.execute("UPDATE itens SET classe = ?, nome = ?, kcal_100g = ?, corrigido = 1 WHERE id = ?",
                    (nova_classe, novo_nome, novas_kcal, item_id))
    return True


def remover_item(item_id, removido=True):
    with conectar() as con:
        con.execute("UPDATE itens SET removido = ? WHERE id = ?", (1 if removido else 0, item_id))


def editar_alimento(classe, kcal_100g):
    """Muda o valor PADRÃO (vale para os próximos alimentos; os já salvos não mudam)."""
    with conectar() as con:
        con.execute("UPDATE alimentos SET kcal_100g = ? WHERE classe = ?", (float(kcal_100g), classe))
