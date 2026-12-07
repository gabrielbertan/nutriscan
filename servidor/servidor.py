# servidor.py  -  NutriScan, servidor Python (passos 4a + 4b + 4c)
# Conecta na AWS IoT Core como o Thing "nutriscan-servidor", assina tudo que
# começa com nutriscan/ e:
#   - guarda cada foto da câmera   -> dados/fotos/refeicao_0005/clique_1.jpg
#   - guarda cada evento da balança -> uma linha em dados/eventos.jsonl
#   - (4b) quando tem a foto e o peso do clique N e do clique N-1, descobre o alimento
#     novo, calcula as kcal e publica em nutriscan/servidor/resultado
#     (e guarda uma linha em dados/resultados.jsonl)
#   - (4c) grava tudo no banco dados/nutriscan.db e abre o dashboard em http://localhost:8000
#
# Rodar:  D:\nutriscan_venv\Scripts\python.exe servidor.py
# Parar: Ctrl+C

import json
import os
from datetime import datetime
from pathlib import Path

import paho.mqtt.client as mqtt
from PIL import Image

import banco
import painel
from reconhecimento import NOMES_PT, Reconhecedor

# ---------------- Configurações ----------------
# Path(__file__).parent = a pasta onde este arquivo está. Tudo é relativo a ela,
# então funciona igual no Windows e no EC2 (Linux).
PASTA_BASE = Path(__file__).parent
# Pasta das credenciais do servidor (fica FORA da pasta do código).
# Troque pelo caminho da sua pasta, ou defina a variável de ambiente NUTRISCAN_CERTS.
# O r antes das aspas ("texto cru") faz o Python não confundir as barras \ do Windows.
PASTA_CERTS = Path(os.environ.get("NUTRISCAN_CERTS", r"C:\Users\gabri\Desktop\credenciais\credenciais servidor"))
PASTA_DADOS = PASTA_BASE / "dados"
PASTA_FOTOS = PASTA_DADOS / "fotos"
ARQUIVO_EVENTOS = PASTA_DADOS / "eventos.jsonl"
ARQUIVO_RESULTADOS = PASTA_DADOS / "resultados.jsonl"
ARQUIVO_MODELO = PASTA_BASE / "modelo" / "nutriscan_resnet18_v3.pt"
ARQUIVO_BANCO = PASTA_DADOS / "nutriscan.db"
# Dashboard: 127.0.0.1 = só este computador abre. No EC2 usaremos NUTRISCAN_HOST=0.0.0.0
HOST_PAINEL = os.environ.get("NUTRISCAN_HOST", "127.0.0.1")
PORTA_PAINEL = int(os.environ.get("NUTRISCAN_PORTA", "8000"))

# os.environ.get(nome, padrão): lê uma variável de ambiente; se ela não existir,
# usa o valor padrão. Assim dá para mudar no EC2 sem editar o código.
ENDPOINT = os.environ.get("NUTRISCAN_ENDPOINT", "a1nlh2aek7idxu-ats.iot.us-east-2.amazonaws.com")
CLIENT_ID = "nutriscan-servidor"          # tem que ser igual ao da policy
TOPICO_ESTADO = "nutriscan/servidor/estado"
TOPICO_RESULTADO = "nutriscan/servidor/resultado"

# ---------------- Memória do servidor ----------------
reconhecedor = None   # a rede; é carregada no main()
pesos = {}            # (refeição, clique) -> peso em gramas que a balança mandou
analisados = set()    # (refeição, clique) já analisados, para não repetir


def achar_arquivo(padrao):
    """Procura na PASTA_CERTS o arquivo cujo nome combina com o padrão.
    Ex.: "*-certificate.pem.crt" acha "a1b2c3...-certificate.pem.crt" (o * vale qualquer texto),
    então não precisa renomear os arquivos baixados da AWS."""
    achados = list(PASTA_CERTS.glob(padrao))
    if len(achados) != 1:
        raise SystemExit(f"Esperava 1 arquivo '{padrao}' em {PASTA_CERTS}, achei {len(achados)}")
    return str(achados[0])   # str(): converte o caminho em texto


def agora():
    """Data e hora atual como texto, ex.: 2026-11-27T14:30:05"""
    return datetime.now().isoformat(timespec="seconds")


# ---------------- O que fazer com cada tipo de mensagem ----------------
def salvar_foto(topico, conteudo):
    # topico = "nutriscan/camera/foto/5/1"  ->  partes = ["nutriscan","camera","foto","5","1"]
    partes = topico.split("/")
    refeicao, clique = int(partes[3]), int(partes[4])

    # Todo JPEG começa com os bytes FF D8. Se não começar, a foto chegou quebrada.
    if not conteudo.startswith(b"\xff\xd8"):
        print(f"[{agora()}] AVISO: {topico} não parece um JPEG ({len(conteudo)} bytes), ignorado")
        return

    pasta = PASTA_FOTOS / f"refeicao_{refeicao:04d}"   # :04d = completa com zeros (0005)
    pasta.mkdir(parents=True, exist_ok=True)           # cria a pasta se não existir
    arquivo = pasta / f"clique_{clique}.jpg"
    arquivo.write_bytes(conteudo)                      # grava os bytes do JPEG como estão
    print(f"[{agora()}] FOTO   refeição {refeicao}, clique {clique}: {len(conteudo)} bytes -> {arquivo}")
    return refeicao, clique


def salvar_evento(conteudo):
    evento = json.loads(conteudo)          # texto JSON -> dicionário Python
    evento["recebido_em"] = agora()        # anota quando o servidor recebeu
    PASTA_DADOS.mkdir(parents=True, exist_ok=True)   # recria a pasta se ela foi apagada
    # "a" = append: escreve no FIM do arquivo, sem apagar o que já tinha.
    with open(ARQUIVO_EVENTOS, "a", encoding="utf-8") as f:
        f.write(json.dumps(evento, ensure_ascii=False) + "\n")
    print(f"[{agora()}] EVENTO {evento.get('acao')}: refeição {evento.get('refeicao')}, "
          f"clique {evento.get('clique')}, peso {evento.get('peso_g')} g")
    pesos[(evento["refeicao"], evento["clique"])] = evento["peso_g"]
    if evento.get("acao") == "nova_refeicao":
        banco.nova_refeicao(evento["refeicao"], evento["recebido_em"])   # aparece no dashboard
    return evento["refeicao"], evento["clique"]


def carregar_pesos_do_disco():
    """Se o servidor for reiniciado no meio de uma refeição, recupera os pesos
    que já tinham chegado, lendo o eventos.jsonl."""
    if not ARQUIVO_EVENTOS.exists():
        return
    with open(ARQUIVO_EVENTOS, encoding="utf-8") as f:
        for linha in f:
            try:
                ev = json.loads(linha)
                pesos[(ev["refeicao"], ev["clique"])] = ev["peso_g"]
            except (ValueError, KeyError):
                pass   # linha estranha: ignora


# ---------------- Passo 4b: reconhecer o alimento ----------------
def tentar_analisar(cliente, refeicao, clique):
    """Chamada a cada foto ou evento que chega. Só faz algo quando já tem
    TUDO de que precisa (as duas fotos e os dois pesos), não importa a ordem
    em que chegaram."""
    pasta = PASTA_FOTOS / f"refeicao_{refeicao:04d}"
    foto_atual = pasta / f"clique_{clique}.jpg"

    if clique == 0:
        # prato vazio: só guarda onde o prato está, para usar nos próximos cliques
        if foto_atual.exists():
            reconhecedor.registrar_prato_vazio(refeicao, Image.open(foto_atual))
            print(f"[{agora()}] PRATO  refeição {refeicao}: foto de referência registrada")
        return

    foto_anterior = pasta / f"clique_{clique - 1}.jpg"
    if (refeicao, clique) in analisados:
        return
    if not (foto_atual.exists() and foto_anterior.exists()):
        return    # falta foto: espera a próxima mensagem
    if (refeicao, clique) not in pesos or (refeicao, clique - 1) not in pesos:
        return    # falta peso: espera a próxima mensagem
    analisados.add((refeicao, clique))

    # 1) a rede: o que é o alimento novo?
    r = reconhecedor.analisar(refeicao, Image.open(foto_anterior), Image.open(foto_atual),
                              pasta_saida=pasta, clique=clique)

    # 2) a balança: quanto ele pesa? (peso agora - peso antes)
    peso_alimento = round(pesos[(refeicao, clique)] - pesos[(refeicao, clique - 1)], 1)

    resultado = {"refeicao": refeicao, "clique": clique, "peso_g": peso_alimento,
                 "analisado_em": agora(), **r}
    if "classe" in r:
        resultado["nome"] = NOMES_PT[r["classe"]]
        # kcal/100 g vem do banco: se você editou na "Tabela de kcal" do dashboard, vale o novo valor
        resultado["kcal"] = round(peso_alimento * banco.kcal_de(r["classe"]) / 100)

    # 3) avisa todo mundo (dashboard, futuramente) e guarda no disco
    cliente.publish(TOPICO_RESULTADO, json.dumps(resultado, ensure_ascii=False), qos=1)
    with open(ARQUIVO_RESULTADOS, "a", encoding="utf-8") as f:
        f.write(json.dumps(resultado, ensure_ascii=False) + "\n")
    banco.salvar_item(resultado)   # (4c) o dashboard lê daqui

    if "classe" in r:
        aviso = "  (máscara suspeita!)" if r["suspeita"] else ""
        if r.get("desloc", [0, 0]) != [0, 0]:
            aviso += f"  (câmera mexeu {r['desloc'][1]} px p/ lado, {r['desloc'][0]} px p/ baixo: fotos alinhadas)"
        top3 = ", ".join(f"{NOMES_PT[c]} {p:.0%}" for c, p in r["top3"])
        print(f"[{agora()}] >>> refeição {refeicao}, clique {clique}: {resultado['nome'].upper()} "
              f"{r['confianca']:.0%}, {peso_alimento} g, {resultado['kcal']} kcal{aviso}   [top-3: {top3}]")
    else:
        print(f"[{agora()}] >>> refeição {refeicao}, clique {clique}: não achou alimento novo ({r['erro']})")


# ---------------- Funções chamadas pela paho-mqtt ----------------
def ao_conectar(cliente, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print(f"[{agora()}] Falhou ao conectar: {reason_code}")
        return
    print(f"[{agora()}] Conectado na AWS IoT Core!")
    # Assinamos AQUI (e não só uma vez no começo) porque, se a conexão cair e voltar,
    # esta função roda de novo e a assinatura é refeita.
    cliente.subscribe("nutriscan/#", qos=1)
    cliente.publish(TOPICO_ESTADO, json.dumps({"presenca": "online"}), qos=1, retain=True)


def ao_receber(cliente, userdata, msg):
    try:
        if msg.topic.startswith("nutriscan/camera/foto/"):
            chave = salvar_foto(msg.topic, msg.payload)
            if chave:
                tentar_analisar(cliente, *chave)
        elif msg.topic == "nutriscan/balanca/evento":
            tentar_analisar(cliente, *salvar_evento(msg.payload))
        elif msg.topic == TOPICO_RESULTADO:
            pass   # é o nosso próprio resultado voltando; já foi mostrado
        else:
            # estados (online/offline) e nossos próprios tópicos: só mostra na tela
            print(f"[{agora()}] {msg.topic}: {msg.payload[:100].decode(errors='replace')}")
    except Exception as erro:
        # Um erro numa mensagem não pode derrubar o servidor inteiro.
        print(f"[{agora()}] ERRO ao tratar {msg.topic}: {erro!r}")


def ao_desconectar(cliente, userdata, flags, reason_code, properties):
    print(f"[{agora()}] Desconectado ({reason_code}). A paho tenta reconectar sozinha...")


# ---------------- Programa principal ----------------
def main():
    global reconhecedor
    PASTA_FOTOS.mkdir(parents=True, exist_ok=True)
    print("Carregando a rede neural...")
    reconhecedor = Reconhecedor(ARQUIVO_MODELO)
    carregar_pesos_do_disco()
    banco.iniciar(ARQUIVO_BANCO, ARQUIVO_EVENTOS, ARQUIVO_RESULTADOS)
    painel.iniciar_em_segundo_plano(HOST_PAINEL, PORTA_PAINEL)
    print(f"Dashboard: http://localhost:{PORTA_PAINEL}")

    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID)
    cliente.on_connect = ao_conectar
    cliente.on_message = ao_receber
    cliente.on_disconnect = ao_desconectar

    # As 3 "chaves" do TLS, iguais às do credenciais_aws.h das ESPs
    cliente.tls_set(
        ca_certs=achar_arquivo("AmazonRootCA1.pem"),
        certfile=achar_arquivo("*certificate.pem.crt"),
        keyfile=achar_arquivo("*private.pem.key"),
    )
    # Last Will: se o servidor cair, a AWS publica "offline" por ele
    cliente.will_set(TOPICO_ESTADO, json.dumps({"presenca": "offline"}), qos=1, retain=True)

    print(f"Conectando em {ENDPOINT} como {CLIENT_ID}...")
    cliente.connect(ENDPOINT, 8883, keepalive=60)
    try:
        cliente.loop_forever()   # fica esperando mensagens (e reconecta se cair)
    except KeyboardInterrupt:
        print("\nEncerrando...")
        cliente.publish(TOPICO_ESTADO, json.dumps({"presenca": "offline"}), qos=1, retain=True)
        cliente.disconnect()


if __name__ == "__main__":
    main()
