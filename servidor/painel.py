# painel.py  -  NutriScan, passo 4c
# O site (dashboard), feito com FastAPI. Roda JUNTO com o servidor.py, no mesmo comando.
# Abra no navegador:  http://localhost:8000
#
# FastAPI: cada função com @app.get(...) / @app.post(...) responde a um endereço.
# As que começam com /api devolvem JSON (dados); a página (web/index.html) usa esses
# dados com JavaScript para desenhar a tela.

import io
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel

import banco
from reconhecimento import CLASSES, achar_prato, corrigir_cor, ganho_de_cor

PASTA_BASE = Path(__file__).parent
PASTA_FOTOS = PASTA_BASE / "dados" / "fotos"
PAGINA = PASTA_BASE / "web" / "index.html"

app = FastAPI(title="NutriScan")


@app.middleware("http")
async def sem_cache(request, call_next):
    """Os dados mudam o tempo todo: pede para ninguém no caminho (Amplify/CloudFront,
    navegador) guardar cópia das respostas da /api."""
    if request.method == "OPTIONS":
        # "Pré-voo" do CORS: antes de um POST/PUT/DELETE vindo do site do Amplify, o navegador
        # pergunta se pode. Quem responde os cabeçalhos CORS é o API Gateway; aqui só dizemos "ok".
        return Response(status_code=204)
    resposta = await call_next(request)
    if request.url.path.startswith("/api/"):
        resposta.headers["Cache-Control"] = "no-store"
    return resposta


# ---------------- Página ----------------
@app.get("/")
def pagina():
    return FileResponse(PAGINA)


@app.get("/recorte/{refeicao}/{clique}")
def recorte(refeicao: int, clique: int):
    """A imagem do recorte que a rede viu (para você conferir na tela)."""
    arquivo = PASTA_FOTOS / f"refeicao_{refeicao:04d}" / f"clique_{clique}_recorte.png"
    if not arquivo.exists():
        raise HTTPException(404, "sem recorte")
    return FileResponse(arquivo)


# ---------------- Foto do prato ----------------
def ultima_foto(refeicao_id):
    """Número do clique da foto mais recente que já chegou dessa refeição (ou None)."""
    pasta = PASTA_FOTOS / f"refeicao_{refeicao_id:04d}"
    cliques = [int(f.stem.split("_")[1]) for f in pasta.glob("clique_*.jpg")] if pasta.exists() else []
    return max(cliques) if cliques else None


_ganhos = {}   # refeição -> correção de cor (calculada uma vez e guardada)


def ganho_da_refeicao(refeicao_id):
    """Correção de cor calculada no prato vazio (clique 0), igual à do reconhecimento."""
    if refeicao_id not in _ganhos:
        vazia = PASTA_FOTOS / f"refeicao_{refeicao_id:04d}" / "clique_0.jpg"
        if not vazia.exists():
            return None            # a foto 0 ainda não chegou: tenta de novo na próxima vez
        foto = Image.open(vazia)
        _ganhos[refeicao_id] = ganho_de_cor(foto, achar_prato(foto))
    return _ganhos[refeicao_id]


@app.get("/foto/{refeicao_id}/{clique}")
def foto(refeicao_id: int, clique: int):
    """A foto inteira do prato naquele clique, com a cor corrigida (sem o azulado da ESP32-CAM)."""
    arquivo = PASTA_FOTOS / f"refeicao_{refeicao_id:04d}" / f"clique_{clique}.jpg"
    if not arquivo.exists():
        raise HTTPException(404, "sem foto")
    img = Image.open(arquivo).convert("RGB")
    ganho = ganho_da_refeicao(refeicao_id)
    if ganho is not None:
        img = corrigir_cor(img, ganho)
    saida = io.BytesIO()
    img.save(saida, "JPEG", quality=92)
    return Response(saida.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=3600"})


# ---------------- API: leitura ----------------
@app.get("/api/refeicao/atual")
def api_refeicao_atual():
    r = banco.refeicao_atual() or {"id": None, "itens": [], "total_kcal": 0, "total_g": 0}
    r["foto"] = ultima_foto(r["id"]) if r["id"] is not None else None
    return r


@app.get("/api/refeicao/{refeicao_id}")
def api_refeicao(refeicao_id: int):
    r = banco.refeicao(refeicao_id)
    if r is None:
        raise HTTPException(404, "refeição não existe")
    r["foto"] = ultima_foto(refeicao_id)
    return r


@app.get("/api/historico")
def api_historico(limite: int = 30):
    return banco.historico(limite)


@app.get("/api/alimentos")
def api_alimentos():
    return banco.alimentos()


# ---------------- API: correções ----------------
# BaseModel: descreve o JSON que a página manda. O FastAPI confere os tipos sozinho.
class Correcao(BaseModel):
    classe: str | None = None       # uma das 7 classes, ou "outro"
    nome: str | None = None         # usado quando classe = "outro"
    kcal_100g: float | None = None  # nova kcal/100 g (opcional)


@app.post("/api/item/{item_id}/corrigir")
def api_corrigir(item_id: int, c: Correcao):
    if c.classe and c.classe != "outro" and c.classe not in CLASSES:
        raise HTTPException(400, "classe inválida")
    if c.classe == "outro" and not (c.nome and c.nome.strip()):
        raise HTTPException(400, "digite o nome do alimento")
    if c.kcal_100g is not None and not (0 <= c.kcal_100g <= 1000):
        raise HTTPException(400, "kcal/100 g fora do normal (0 a 1000)")
    if not banco.corrigir_item(item_id, c.classe, c.nome, c.kcal_100g):
        raise HTTPException(404, "item não existe")
    return {"ok": True}


@app.delete("/api/item/{item_id}")
def api_remover(item_id: int):
    banco.remover_item(item_id)
    return {"ok": True}


@app.post("/api/item/{item_id}/restaurar")
def api_restaurar(item_id: int):
    banco.remover_item(item_id, removido=False)
    return {"ok": True}


class Kcal(BaseModel):
    kcal_100g: float


@app.put("/api/alimentos/{classe}")
def api_editar_alimento(classe: str, k: Kcal):
    if classe not in CLASSES or not (0 <= k.kcal_100g <= 1000):
        raise HTTPException(400, "valor inválido")
    banco.editar_alimento(classe, k.kcal_100g)
    return {"ok": True}


# ---------------- Ligar o site numa thread separada ----------------
def iniciar_em_segundo_plano(host="127.0.0.1", porta=8000):
    """O servidor MQTT fica preso no loop_forever(). Por isso o site roda em outra
    'thread' (uma segunda linha de execução dentro do mesmo programa).
    host 127.0.0.1 = só este computador acessa. No EC2 vamos usar 0.0.0.0."""
    config = uvicorn.Config(app, host=host, port=porta, log_level="warning")
    servidor_web = uvicorn.Server(config)
    threading.Thread(target=servidor_web.run, daemon=True).start()
    return servidor_web
