# NutriScan

Balança inteligente que reconhece o alimento colocado no prato e calcula as calorias.
Projeto da disciplina de Internet das Coisas (UTFPR, Câmpus Pato Branco, 2026).

**Equipe:** Danillo Filho, Gabriel Bertan e Eduardo Trentin.

## Problema e função principal

Quem controla a alimentação precisa pesar cada alimento e procurar as calorias numa tabela, ou estimar a porção "a olho". O NutriScan automatiza as duas partes:

1. O usuário põe o prato vazio na balança e aperta o **botão branco** (nova refeição).
2. Coloca um alimento e aperta o **botão vermelho**. Repete para cada alimento.
3. A cada clique, a balança envia o peso e a câmera tira uma foto. O servidor compara a foto com a anterior, recorta só o alimento novo e uma rede neural (ResNet18) diz qual é.
4. Calorias = peso do alimento × kcal por 100 g (tabela TACO). O site mostra a refeição ao vivo e permite corrigir a classificação.

Alimentos reconhecidos: arroz, feijão, carne bovina, frango, batata frita, salada e tomate.

## Arquitetura

![Arquitetura](docs/arquitetura.png)

| Camada | Componentes |
| --- | --- |
| Dispositivos | ESP32 DevKit (balança: célula de carga + HX711, OLED, 3 botões) e ESP32-CAM AI-Thinker (câmera) |
| Conectividade | Wi-Fi 2,4 GHz; MQTT sobre TLS (porta 8883) com certificados X.509; MQTT sobre WebSocket (443) no navegador |
| Plataforma (AWS, us-east-2) | AWS IoT Core, Amazon EC2 (servidor Python), Amazon Cognito, Amazon API Gateway |
| Aplicação | Site estático no AWS Amplify Hosting |

### Tópicos MQTT

| Tópico | Publica | Assina | Conteúdo |
| --- | --- | --- | --- |
| `nutriscan/balanca/evento` | Balança | Câmera, servidor | JSON: `acao`, `refeicao`, `clique`, `peso_g`, `estavel`, `sequencia` |
| `nutriscan/camera/foto/<refeicao>/<clique>` | Câmera | Servidor | JPEG 640×480 (~11 KB) |
| `nutriscan/servidor/resultado` | Servidor | Site | JSON: alimento, confiança, top-3, peso, kcal |
| `nutriscan/<parte>/estado` | Cada parte | Site | `online` / `offline` (mensagem retida + Last Will) |

### Processamento de um clique

![Processamento](docs/pipeline.jpg)

Foto anterior, foto nova, máscara do alimento novo e recorte enviado à rede.

## Estrutura do repositório

```
firmware/
  balanca_aws/   firmware da balança (ESP32 DevKit)
  camera_aws/    firmware da câmera (ESP32-CAM)
servidor/
  servidor.py        cliente MQTT: recebe fotos e pesos, chama o reconhecimento, publica o resultado
  reconhecimento.py  visão computacional (prato, cor, alinhamento, máscara, recorte) + ResNet18
  banco.py           banco SQLite (refeições, itens, tabela de kcal)
  painel.py          API FastAPI (porta 8000)
  web/index.html     site (hospedado no Amplify)
  modelo/            coloque aqui o nutriscan_resnet18_v4.pt
treinamento/
  treinamento_resnet18_v4.ipynb   notebook do Google Colab (dados, aumento, treino em 2 fases)
docs/                figuras
```

## Materiais

| Item | Qtd. |
| --- | --- |
| ESP32 DevKit 30 pinos | 1 |
| Célula de carga + módulo HX711 | 1 |
| Display OLED 128×64 I2C (SSD1306) | 1 |
| Botões (branco, vermelho, azul) | 3 |
| ESP32-CAM AI-Thinker (OV2640) + adaptador USB | 1 |
| Estrutura impressa em 3D (suporte da câmera sobre a balança) | 1 |
| Prato branco | 1 |

### Ligações da balança

| Componente | Pino da ESP32 |
| --- | --- |
| HX711 DT / SCK | GPIO 19 / GPIO 18 |
| OLED SDA / SCL | GPIO 21 / GPIO 22 |
| Botão branco (nova refeição) | GPIO 23 |
| Botão vermelho (alimento) | GPIO 17 |
| Botão azul (calibração) | GPIO 16 |

Os botões usam `INPUT_PULLUP` (ligados entre o pino e o GND).

## Como executar

### 1. AWS IoT Core

1. Na região **us-east-2 (Ohio)**, crie três Things: `nutriscan-balanca`, `nutriscan-camera` e `nutriscan-servidor`.
2. Para cada um, gere o certificado e baixe: certificado, chave privada e `AmazonRootCA1.pem`.
3. Crie uma política para cada Thing com `iot:Connect` (client ID igual ao nome do Thing), `iot:Publish` e `iot:RetainPublish` nos tópicos que ele publica, e `iot:Subscribe`/`iot:Receive` nos que ele assina. Sem `iot:RetainPublish` a AWS derruba a conexão ao publicar o estado retido.
4. Anote o endpoint em *Settings > Device data endpoint*.

### 2. Firmware (Arduino IDE)

- Placas: pacote **esp32** (Espressif). Balança: "ESP32 Dev Module". Câmera: "AI Thinker ESP32-CAM", com *Partition Scheme* "Huge APP (3MB No OTA)".
- Bibliotecas: HX711 (Bogdan Necula), Adafruit SSD1306 + Adafruit GFX, WiFiManager (tzapu), PubSubClient (Nick O'Leary), ArduinoJson 7 (Benoit Blanchon).
- Em cada pasta de firmware, copie `credenciais_aws.exemplo.h` para `credenciais_aws.h` e preencha com o endpoint e os certificados do Thing correspondente.
- Wi-Fi: na primeira vez, cada placa cria a rede `NutriScan-Balanca` ou `NutriScan-Camera`. Conecte nela pelo celular e escolha a rede Wi-Fi (2,4 GHz).
- Calibração da balança: botão azul em 2 toques (vazia, depois objeto de 205 g) ou, no Serial Monitor (115200), `t` (tara) e `c 205`. O fator fica salvo na memória flash.
- A ESP32-CAM precisa de uma fonte USB forte; em notebook na bateria ela pode reiniciar.

### 3. Servidor (local ou EC2)

Requer Python 3.11+.

```bash
cd servidor
python -m venv venv
venv/bin/pip install -r requirements.txt          # Windows: venv\Scripts\pip
# coloque o modelo em servidor/modelo/nutriscan_resnet18_v4.pt
export NUTRISCAN_CERTS=/caminho/para/certs         # pasta com AmazonRootCA1.pem, *certificate.pem.crt e *private.pem.key
export NUTRISCAN_ENDPOINT=xxxxxxxxxxxxxx-ats.iot.us-east-2.amazonaws.com
export NUTRISCAN_HOST=0.0.0.0                      # padrão 127.0.0.1 (só o próprio computador)
venv/bin/python servidor.py
```

O servidor cria `servidor/dados/` (fotos, eventos, resultados e `nutriscan.db`) e abre a API em `http://<host>:8000`.

**No EC2** (usado no projeto): Ubuntu 24.04, t3.small, 20 GB, IP elástico, grupo de segurança com SSH só do IP da equipe e porta 8000. O servidor roda como serviço do systemd, por exemplo:

```ini
# /etc/systemd/system/nutriscan.service
[Unit]
Description=NutriScan
After=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/servidor
Environment=NUTRISCAN_CERTS=/home/ubuntu/certs
Environment=NUTRISCAN_HOST=0.0.0.0
ExecStart=/home/ubuntu/venv/bin/python servidor.py
Restart=always

[Install]
WantedBy=multi-user.target
```

`sudo systemctl enable --now nutriscan` liga o serviço; `journalctl -u nutriscan -f` mostra o log.

### 4. Site

- **Cognito:** crie um *identity pool* com acesso de visitante. No papel de visitante, permita apenas `iot:Connect` (client ID `nutriscan-web-*`), `iot:Subscribe` e `iot:Receive` em `nutriscan/servidor/resultado` e nos três tópicos de estado.
- **API Gateway:** crie um HTTP API com a rota `ANY /{proxy+}` apontando para `http://<IP-do-EC2>:8000/{proxy}` e CORS liberado para o domínio do site.
- Em `servidor/web/index.html`, ajuste `AWS_ENDPOINT`, `AWS_POOL_ID` e `API_BASE`.
- **Amplify:** compacte a pasta `web/` em zip e publique em *Deployments > Create deployment*.

Para testar localmente sem o Amplify, abra `http://localhost:8000` com o servidor rodando.

### 5. Treinamento (opcional)

Abra `treinamento/treinamento_resnet18_v4.ipynb` no Google Colab com GPU. Ele usa o conjunto [Brazilian food images](https://data.mendeley.com/datasets/7n36jtcpv3/2) (de Carvalho, 2023; 7 das 20 classes) mais imagens próprias, e gera `nutriscan_resnet18_v4.pt`.

## Versão usada nos testes

- Modelo: `nutriscan_resnet18_v4.pt` (06/12/2026), 97,7% na validação (127 de 130 recortes).
- Firmware e servidor: versão deste repositório em 07/12/2026.

## Limitações conhecidas

- Reconhece só 7 alimentos; os demais dependem da correção manual no site.
- A iluminação influencia o reconhecimento.
- Sem login; a porta 8000 do EC2 fica aberta e o trecho API Gateway → EC2 usa HTTP.
- As ESP32 publicam com QoS 0 (limite da biblioteca PubSubClient).

## Contribuição de cada integrante

| Integrante | Contribuição |
| --- | --- |
| Gabriel Bertan | Classificador: dataset, máscaras e recortes, treinamento da ResNet18 e processamento de imagem do reconhecimento |
| Eduardo Trentin | Parte da AWS: IoT Core (Things, certificados, políticas), EC2, Cognito, API Gateway e Amplify |
| Danillo Filho | Impressão 3D da estrutura |
