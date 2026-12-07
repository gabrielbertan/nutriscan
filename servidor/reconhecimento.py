# reconhecimento.py  -  NutriScan, passo 4b
# Tudo que transforma "foto de antes + foto de depois" em "qual alimento foi colocado".
# São as mesmas funções do notebook (células 6, 9 e 39), trazidas para cá:
#   achar_prato, mascara_por_diferenca, recortar_com_mascara, transform_validacao.
# O servidor.py só chama Reconhecedor.analisar(...).

from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from scipy import ndimage
from torchvision import transforms as T
from torchvision.models import resnet18

# Mesma ordem do notebook: classes = sorted(nomes das pastas do training_set)
CLASSES = ["beans", "beef", "chicken", "fries", "rice", "salad", "tomato"]

# Nome em português para mostrar ao usuário
NOMES_PT = {
    "beans": "feijão", "beef": "carne", "chicken": "frango", "fries": "batata frita",
    "rice": "arroz", "salad": "salada", "tomato": "tomate",
}

# kcal por 100 g (valores aproximados da tabela TACO, alimento pronto).
# No passo 4c o usuário vai poder corrigir esses valores no dashboard.
KCAL_100G = {
    "beans": 76,     # feijão carioca cozido
    "beef": 219,     # carne bovina grelhada (patinho)
    "chicken": 159,  # peito de frango grelhado
    "fries": 267,    # batata frita
    "rice": 128,     # arroz branco cozido
    "salad": 11,     # alface
    "tomato": 15,    # tomate cru
}

TAMANHO = 224
LARGURA = 640
MEDIA = [0.485, 0.456, 0.406]
DESVIO = [0.229, 0.224, 0.225]

# Igual ao transform_validacao do notebook: sem nada aleatório
transform_validacao = T.Compose([
    T.Resize((TAMANHO, TAMANHO)),
    T.ToTensor(),
    T.Normalize(MEDIA, DESVIO),
])


# ---------------- Funções de imagem (iguais às do notebook) ----------------
def limiar_otsu(valores):
    """Mesma ideia do threshold_otsu do scikit-image, feita só com NumPy
    (assim não precisamos instalar mais uma biblioteca).
    Testa todos os cortes possíveis do histograma e escolhe o que melhor separa
    os valores em dois grupos (claro x escuro, mudou x não mudou)."""
    hist, bordas = np.histogram(valores, bins=256)
    centros = (bordas[:-1] + bordas[1:]) / 2
    peso1 = np.cumsum(hist)                    # quantos valores ficam abaixo de cada corte
    peso2 = np.cumsum(hist[::-1])[::-1]        # quantos ficam acima
    media1 = np.cumsum(hist * centros) / np.maximum(peso1, 1)
    media2 = (np.cumsum((hist * centros)[::-1]) / np.maximum(peso2[::-1], 1))[::-1]
    variancia = peso1[:-1] * peso2[1:] * (media1[:-1] - media2[1:]) ** 2
    return centros[np.argmax(variancia)]


def preparar(foto):
    altura = int(foto.height * LARGURA / foto.width)
    return np.array(foto.convert("RGB").resize((LARGURA, altura))).astype(np.float32)


def achar_prato(foto_vazia, encolher=10):
    a = preparar(foto_vazia)
    cinza = ndimage.gaussian_filter(a.mean(axis=2), sigma=3)
    claro = cinza > limiar_otsu(cinza)
    claro = ndimage.binary_opening(claro, iterations=3)
    manchas, n = ndimage.label(claro)
    if n == 0:
        return np.ones(cinza.shape, bool)
    tamanhos = ndimage.sum(claro, manchas, range(1, n + 1))
    prato = manchas == (np.argmax(tamanhos) + 1)
    prato = ndimage.binary_fill_holes(prato)
    prato = ndimage.binary_erosion(prato, iterations=encolher)
    if not (0.15 < prato.mean() < 0.95):
        return np.ones(cinza.shape, bool)
    return prato


def mascara_por_diferenca(antes, depois, prato=None, limiar_min=15, max_area=0.6):
    a = preparar(antes)
    d = preparar(depois)
    if prato is None:
        prato = np.ones(a.shape[:2], bool)
    a = ndimage.gaussian_filter(a, sigma=(2, 2, 0))
    d = ndimage.gaussian_filter(d, sigma=(2, 2, 0))
    ganho = np.median((a + 1) / (d + 1), axis=(0, 1))
    d = np.clip(d * ganho, 0, 255)
    dif = np.abs(d - a).max(axis=2)
    dif[~prato] = 0
    limiar = max(limiar_otsu(dif[prato]), limiar_min)
    mask = dif > limiar
    mask = ndimage.binary_opening(mask, iterations=2)
    mask = ndimage.binary_closing(mask, iterations=5)
    mask = ndimage.binary_fill_holes(mask)
    manchas, n = ndimage.label(mask)
    if n > 0:
        tamanhos = ndimage.sum(mask, manchas, range(1, n + 1))
        mask = manchas == (np.argmax(tamanhos) + 1)
    area = mask.sum() / prato.sum()
    info = {"limiar": round(float(limiar), 1), "area": round(float(area), 2),
            "suspeita": bool(area > max_area or area < 0.01)}
    foto = preparar(depois).astype(np.uint8)
    return foto, mask, info


def recortar_com_mascara(img, mask, margem=0.1):
    if not mask.any():
        return None
    img = img * mask[:, :, None]
    linhas, colunas = np.where(mask)
    y0, y1 = linhas.min(), linhas.max()
    x0, x1 = colunas.min(), colunas.max()
    cy, cx = (y0 + y1) / 2, (x0 + x1) / 2
    lado = max(y1 - y0, x1 - x0) * (1 + margem)
    meio = int(lado / 2)
    y0, y1 = int(cy - meio), int(cy + meio)
    x0, x1 = int(cx - meio), int(cx + meio)
    pad = max(0, -y0, -x0, y1 - img.shape[0], x1 - img.shape[1])
    img = np.pad(img, ((pad, pad), (pad, pad), (0, 0)))
    recorte = img[y0 + pad:y1 + pad, x0 + pad:x1 + pad]
    return Image.fromarray(recorte.astype(np.uint8))


def deslocamento(antes, depois, melhora_minima=0.15):
    """Descobre quantos pixels a imagem 'andou' entre as duas fotos (câmera ou balança
    que se mexeu). Devolve (dy, dx): para baixo e para a direita, em pixels de LARGURA.
    Usa CORRELAÇÃO DE FASE: a FFT descreve a imagem como uma soma de ondas; deslocar a
    imagem só muda a FASE dessas ondas. Comparando só a fase das duas fotos e voltando
    com a FFT inversa, aparece um único ponto claro, na posição do deslocamento."""
    a = preparar(antes).mean(axis=2)            # tons de cinza
    b = preparar(depois).mean(axis=2)
    A = np.fft.fft2(a - a.mean())
    B = np.fft.fft2(b - b.mean())
    R = B * np.conj(A)
    R /= np.abs(R) + 1e-9                       # fica só a fase
    pico = np.fft.ifft2(R).real
    dy, dx = np.unravel_index(pico.argmax(), pico.shape)
    H, W = pico.shape
    if dy > H // 2: dy -= H                     # o resultado "dá a volta": 470 = -10
    if dx > W // 2: dx -= W
    dy, dx = int(dy), int(dx)
    if (dy, dx) == (0, 0):
        return 0, 0

    # Proteção: um alimento grande novo pode enganar a FFT. Só aceitamos o deslocamento
    # se, alinhando, as duas fotos ficarem pelo menos 15% mais parecidas do que sem alinhar.
    def diferenca(y, x):
        valido = ndimage.shift(np.ones_like(a), (y, x), order=0) > 0   # ignora a borda vazia
        return np.abs(ndimage.shift(a, (y, x), order=0) - b)[valido].mean()
    if diferenca(dy, dx) < (1 - melhora_minima) * diferenca(0, 0):
        return dy, dx
    return 0, 0


def mover(foto, dy, dx):
    """Desloca a foto (dy, dx) pixels, já no tamanho LARGURA. A borda que fica vazia
    é preenchida repetindo a última linha/coluna (mode='nearest')."""
    a = preparar(foto).astype(np.uint8)
    return Image.fromarray(ndimage.shift(a, (dy, dx, 0), order=0, mode="nearest"))


def ganho_de_cor(foto_vazia, prato):
    """Correção de cor (balanço de branco) usando o PRATO como referência.
    O prato é branco, então R, G e B dele deveriam ser iguais. Na ESP32-CAM ele sai
    azulado (ex.: R=150, G=158, B=223). Calculamos 3 multiplicadores que deixam o
    prato cinza neutro; aplicados ao recorte, devolvem a cor "real" do alimento."""
    if prato.all():          # não achou o prato (usou a foto toda): melhor não corrigir
        return None
    cor = np.median(preparar(foto_vazia)[prato], axis=0)   # cor típica do prato [R, G, B]
    ganho = cor.mean() / cor                                # ex.: [1.17, 1.11, 0.79]
    return np.clip(ganho, 0.5, 2.0)                         # trava contra valores absurdos


def corrigir_cor(recorte, ganho):
    arr = np.array(recorte).astype(np.float32)
    fundo = arr.sum(axis=2) == 0                 # o fundo preto do recorte continua preto
    arr = np.clip(arr * ganho, 0, 255)           # multiplica cada canal pelo seu ganho
    arr[fundo] = 0
    return Image.fromarray(arr.astype(np.uint8))


# ---------------- A rede ----------------
class Reconhecedor:
    def __init__(self, caminho_modelo):
        # Mesma "forma" de rede do treino: ResNet18 com a fc trocada por 512 -> 7.
        # weights=None: não baixa os pesos do ImageNet, porque vamos carregar os NOSSOS.
        self.modelo = resnet18(weights=None)
        self.modelo.fc = nn.Linear(512, len(CLASSES))
        # map_location="cpu": o arquivo foi salvo numa GPU do Colab; isto traz tudo para a CPU.
        # weights_only=True: só carrega números (pesos), nunca código. É o jeito seguro.
        estado = torch.load(caminho_modelo, map_location="cpu", weights_only=True)
        self.modelo.load_state_dict(estado)
        self.modelo.eval()      # modo "uso", não treino
        self.pratos = {}        # refeição -> máscara do prato (calculada no clique 0)
        self.ganhos = {}        # refeição -> correção de cor (calculada no clique 0)
        self.deslocs = {}       # refeição -> quanto a imagem já andou desde o clique 0 (dy, dx)

    def registrar_prato_vazio(self, refeicao, foto_vazia):
        self.pratos[refeicao] = achar_prato(foto_vazia)
        self.ganhos[refeicao] = ganho_de_cor(foto_vazia, self.pratos[refeicao])
        self.deslocs[refeicao] = (0, 0)

    def classificar(self, recorte):
        with torch.no_grad():
            x = transform_validacao(recorte).unsqueeze(0)       # [1, 3, 224, 224]
            probs = torch.softmax(self.modelo(x), dim=1)[0]     # 7 probabilidades que somam 1
        top = torch.topk(probs, 3)                              # as 3 maiores
        return [(CLASSES[i], round(float(p), 3)) for p, i in zip(top.values, top.indices)]

    def analisar(self, refeicao, foto_antes, foto_depois, pasta_saida=None, clique=None):
        """Compara as duas fotos, recorta o que mudou e classifica.
        Devolve um dicionário com o resultado (ou com 'erro')."""
        if refeicao not in self.pratos:
            # servidor foi reiniciado no meio da refeição: sem a foto 0 na memória,
            # usa a foto toda (funciona, só fica um pouco menos preciso)
            self.pratos[refeicao] = None

        # Alinhamento: se a câmera mexeu entre as duas fotos, "empurra" a foto anterior
        # de volta para cima da atual. O prato (achado no clique 0) também é deslocado,
        # pelo total que a imagem já andou desde o clique 0.
        dy, dx = deslocamento(foto_antes, foto_depois)
        prato = self.pratos[refeicao]
        total = self.deslocs.get(refeicao, (0, 0))
        if (dy, dx) != (0, 0):
            foto_antes = mover(foto_antes, dy, dx)
            total = (total[0] + dy, total[1] + dx)
            self.deslocs[refeicao] = total
        if prato is not None and total != (0, 0):
            prato = ndimage.shift(prato.astype(np.uint8), total, order=0) > 0

        foto, mask, info = mascara_por_diferenca(foto_antes, foto_depois, prato)
        info["desloc"] = [dy, dx]
        recorte = recortar_com_mascara(foto, mask)
        ganho = self.ganhos.get(refeicao)
        if recorte is not None and ganho is not None:
            recorte = corrigir_cor(recorte, ganho)   # o recorte salvo já é o corrigido (o que a rede viu)

        if pasta_saida is not None:   # guarda máscara e recorte para você conferir
            Image.fromarray((mask * 255).astype(np.uint8)).save(pasta_saida / f"clique_{clique}_mascara.png")
            if recorte is not None:
                recorte.save(pasta_saida / f"clique_{clique}_recorte.png")

        if recorte is None:
            return {"erro": "nada mudou entre as fotos", **info}
        top3 = self.classificar(recorte)
        return {"classe": top3[0][0], "confianca": top3[0][1], "top3": top3, **info}
