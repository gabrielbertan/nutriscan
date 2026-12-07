// camera_aws.ino  -  NutriScan, ESP32-CAM (AI-Thinker)
// Escuta os eventos da balança na AWS IoT Core e, a cada botão apertado,
// tira uma foto e publica o JPEG em nutriscan/camera/foto/<refeicao>/<clique>.
//
//  evento "nova_refeicao" (botão branco, prato vazio) -> trava exposição/cor + foto de referência
//  evento "alimento"      (botão vermelho)            -> foto
//
// Placa no Arduino IDE: "AI Thinker ESP32-CAM".
// Se der "Sketch too big": Ferramentas > Partition Scheme > "Huge APP (3MB No OTA)".
// Bibliotecas: WiFiManager (tzapu), PubSubClient (Nick O'Leary), ArduinoJson (Benoit Blanchon)

#include <Arduino.h>
#include "esp_camera.h"
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiManager.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <time.h>
#include "credenciais_aws.h"

// ---------------- Configurações ----------------
const char* CLIENT_ID     = "nutriscan-camera";   // = nome do Thing na AWS
const char* TOPICO_EVENTO = "nutriscan/balanca/evento";
const char* TOPICO_ESTADO = "nutriscan/camera/estado";
const char* NOME_REDE_CONFIG = "NutriScan-Camera";

// ---------------- Pinos da câmera (modelo AI-Thinker) ----------------
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22
#define LED_FLASH          4

// ---------------- Objetos ----------------
WiFiClientSecure conexaoSegura;
PubSubClient mqtt(conexaoSegura);

// Pedido de foto: o "callback" do MQTT só anota o pedido; a foto é tirada no loop.
// (Não é bom fazer coisas demoradas, nem publicar, dentro do callback.)
bool fotoPendente = false;
bool travarAntes = false;
int pedidoRefeicao = 0;
int pedidoClique = 0;

// ---------------- Câmera ----------------
bool iniciarCamera() {
  camera_config_t config = {};   // = {} zera TODOS os campos (sem isso sobra "lixo" da memória)
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;     // a câmera já entrega a foto em JPEG
  config.frame_size = FRAMESIZE_VGA;        // 640 x 480
  config.jpeg_quality = 12;                 // 0-63: menor = melhor qualidade e arquivo maior
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

  if (psramFound()) {
    config.fb_count = 1;                      // 1 buffer, igual ao código de fotos que já funcionava
    config.fb_location = CAMERA_FB_IN_PSRAM;  // usa a memória extra (PSRAM) da ESP32-CAM
    Serial.println("PSRAM encontrada.");
  } else {
    // Sem PSRAM a memória é bem menor: 1 buffer, na memória interna, e foto menor.
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.frame_size = FRAMESIZE_QVGA;       // 320 x 240
    Serial.println("ATENCAO: PSRAM NAO encontrada! Confira Ferramentas > PSRAM > Enabled.");
  }

  esp_err_t erro = esp_camera_init(&config);
  if (erro != ESP_OK) {
    Serial.printf("Erro ao iniciar a camera: 0x%x\n", erro);
    return false;
  }
  return true;
}

// Clique 0 (prato vazio): liga o automático, deixa a câmera se ajustar e TRAVA.
void travarCamera() {
  sensor_t *s = esp_camera_sensor_get();
  s->set_exposure_ctrl(s, 1);   // exposição automática LIGADA
  s->set_gain_ctrl(s, 1);       // ganho automático LIGADO
  s->set_whitebal(s, 1);        // balanço de branco automático LIGADO
  for (int i = 0; i < 10; i++) {          // ~10 fotos descartadas = tempo para se ajustar
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) esp_camera_fb_return(fb);
    delay(100);
  }
  s->set_exposure_ctrl(s, 0);   // DESLIGA: fica com a última exposição
  s->set_gain_ctrl(s, 0);       // DESLIGA: fica com o último ganho
  s->set_wb_mode(s, 3);         // balanço de branco FIXO (1 sol, 2 nublado, 3 escritório, 4 casa)
  Serial.println("Camera travada (exposicao, ganho e cor fixos).");
}

// Toda captura: joga fora o frame velho do buffer e devolve um novo.
camera_fb_t *capturarFoto() {
  for (int i = 0; i < 2; i++) {
    camera_fb_t *velho = esp_camera_fb_get();
    if (velho) esp_camera_fb_return(velho);
  }
  return esp_camera_fb_get();
}

// ---------------- MQTT ----------------
// Chamada automaticamente pela PubSubClient quando chega mensagem num tópico assinado.
void aoReceberMensagem(char* topico, byte* conteudo, unsigned int tamanho) {
  JsonDocument doc;
  if (deserializeJson(doc, conteudo, tamanho)) {   // transforma o texto JSON em campos
    Serial.println("Mensagem com JSON invalido, ignorada.");
    return;
  }
  const char* acao = doc["acao"] | "";
  pedidoRefeicao = doc["refeicao"] | 0;
  pedidoClique = doc["clique"] | 0;
  travarAntes = (strcmp(acao, "nova_refeicao") == 0);
  fotoPendente = (strcmp(acao, "nova_refeicao") == 0 || strcmp(acao, "alimento") == 0);
  Serial.printf("Evento recebido: %s (refeicao %d, clique %d)\n", acao, pedidoRefeicao, pedidoClique);
}

bool conectarAWS() {
  if (mqtt.connected()) return true;
  if (WiFi.status() != WL_CONNECTED) {
    // A ESP32 já tenta reconectar sozinha (autoReconnect). Chamar WiFi.reconnect()
    // de novo no meio da tentativa só gerava o erro "sta is connecting".
    Serial.println("Sem Wi-Fi, esperando a placa reconectar sozinha...");
    return false;
  }
  Serial.printf("Conectando na AWS IoT Core... (memoria livre: %u bytes) ", ESP.getFreeHeap());
  conexaoSegura.stop();

  bool ok = mqtt.connect(CLIENT_ID, TOPICO_ESTADO, 0, true, "{\"presenca\":\"offline\"}");
  if (ok) {
    Serial.println("conectado!");
    mqtt.publish(TOPICO_ESTADO, "{\"presenca\":\"online\"}", true);
    bool assinou = mqtt.subscribe(TOPICO_EVENTO, 1);   // QoS 1: a AWS confirma a entrega
    Serial.println(assinou ? "Assinou o topico da balanca." : "Falhou ao assinar o topico!");
  } else {
    Serial.printf("falhou, codigo %d\n", mqtt.state());
    char erroTLS[100];
    int codigoTLS = conexaoSegura.lastError(erroTLS, sizeof(erroTLS));
    if (codigoTLS != 0) Serial.printf("   erro TLS %d: %s\n", codigoTLS, erroTLS);
  }
  return ok;
}

// Tira a foto e publica o JPEG puro (sem JSON) em pedaços, direto da memória da câmera.
void tirarEPublicarFoto() {
  if (travarAntes) travarCamera();

  camera_fb_t *fb = capturarFoto();
  if (!fb) {
    Serial.println("Falhou ao capturar a foto!");
    return;
  }

  String topico = "nutriscan/camera/foto/" + String(pedidoRefeicao) + "/" + String(pedidoClique);
  Serial.printf("Foto %u bytes -> %s ... ", fb->len, topico.c_str());

  if (!conectarAWS()) {
    Serial.println("FALHOU (sem conexao com a AWS)");
    esp_camera_fb_return(fb);
    return;
  }
  bool ok = mqtt.beginPublish(topico.c_str(), fb->len, false);  // avisa o tamanho total
  if (!ok) Serial.print("[beginPublish falhou] ");

  // Manda de 1 KB em 1 KB. A conexão segura (TLS) às vezes aceita só PARTE
  // de um pedaço; por isso, se write() devolver menos, mandamos o resto de novo.
  size_t enviado = 0;
  unsigned long inicio = millis();
  while (ok && enviado < fb->len) {
    size_t n = min((size_t)1024, fb->len - enviado);
    size_t escritos = mqtt.write(fb->buf + enviado, n);
    enviado += escritos;
    if (escritos == 0) {                          // não conseguiu mandar nada
      if (!mqtt.connected() || millis() - inicio > 15000) ok = false;
      else delay(10);                             // espera um pouco e tenta de novo
    }
  }
  if (ok) ok = mqtt.endPublish();
  Serial.printf("[%u de %u bytes] ", enviado, fb->len);
  if (!ok) Serial.printf("[estado MQTT %d] ", mqtt.state());
  Serial.println(ok ? "ENVIADA" : "FALHOU");

  esp_camera_fb_return(fb);   // devolve a memória da foto para a câmera
}

// ---------------- Wi-Fi ----------------
void conectarWiFi() {
  // Potência do rádio menor = pico de corrente menor ao ligar o Wi-Fi.
  // Evita que a placa reinicie por falta de energia (comum na ESP32-CAM no USB).
  WiFi.mode(WIFI_STA);
  WiFi.setTxPower(WIFI_POWER_15dBm);   // v5: 11 dBm deixava o Wi-Fi caindo
  WiFiManager wm;
  wm.setAPCallback([](WiFiManager *w) {
    Serial.println("Conecte o notebook na rede NutriScan-Camera para configurar o Wi-Fi (192.168.4.1).");
  });
  wm.setConnectTimeout(20);
  wm.setConfigPortalTimeout(180);
  if (!wm.autoConnect(NOME_REDE_CONFIG)) {
    Serial.println("Nao conectou no Wi-Fi. Reiniciando...");
    ESP.restart();
  }
  Serial.print("Wi-Fi conectado! IP: ");
  Serial.println(WiFi.localIP());
}

void acertarRelogio() {
  configTime(-3 * 3600, 0, "pool.ntp.org", "time.google.com");
  time_t agora = time(nullptr);
  unsigned long inicio = millis();
  while (agora < 1700000000 && millis() - inicio < 15000) {
    delay(200);
    agora = time(nullptr);
  }
  Serial.println(agora > 1700000000 ? "Hora acertada." : "Nao conseguiu a hora (NTP).");
}

// ======================================================================
void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println();
  Serial.println("=== NutriScan camera_aws v5 ===");   // para conferir que é a versão nova
  pinMode(LED_FLASH, OUTPUT);
  digitalWrite(LED_FLASH, LOW);   // flash apagado (a luz tem que ser sempre a mesma)

  if (!iniciarCamera()) {
    delay(3000);
    ESP.restart();
  }
  Serial.println("Camera pronta.");

  conectarWiFi();
  acertarRelogio();

  conexaoSegura.setCACert(AWS_ROOT_CA);
  conexaoSegura.setCertificate(AWS_DEVICE_CERT);
  conexaoSegura.setPrivateKey(AWS_PRIVATE_KEY);

  mqtt.setServer(AWS_ENDPOINT, 8883);
  mqtt.setKeepAlive(30);
  mqtt.setBufferSize(1024);          // para RECEBER os eventos (a foto não usa esse buffer)
  mqtt.setCallback(aoReceberMensagem);
  conectarAWS();
}

unsigned long ultimaTentativa = 0;

void loop() {
  if (!mqtt.connected() && millis() - ultimaTentativa > 5000) {
    ultimaTentativa = millis();
    conectarAWS();
  }
  mqtt.loop();   // é aqui dentro que as mensagens chegam e o callback é chamado

  if (fotoPendente) {
    fotoPendente = false;
    tirarEPublicarFoto();
  }
}
