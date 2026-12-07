// balanca_aws.ino  -  NutriScan, ESP32 da balança
// Lê o peso (HX711), mostra no display (OLED), lê os 3 botões e publica
// os eventos na AWS IoT Core por MQTT.
//
// Botões:  branco   (GPIO 23) = TARA = começa refeição nova com o prato vazio (clique 0 + foto de referência)
//          vermelho (GPIO 17) = TIRAR FOTO = registra o alimento que acabou de ser colocado (clique 1, 2, 3...)
//          azul     (GPIO 16) = CALIBRAR em 2 toques: 1º com a balança vazia, 2º com o peso de PESO_CALIBRACAO
//          branco segurado ao LIGAR a placa = apagar o Wi-Fi salvo
//
// Serial Monitor (115200, New Line): "t" = tara, "c 205" = calibrar com 205 g
//
// Bibliotecas (Ferramentas > Gerenciar bibliotecas):
//   HX711 (Bogdan Necula), Adafruit SSD1306 (+ GFX), WiFiManager (tzapu),
//   PubSubClient (Nick O'Leary), ArduinoJson (Benoit Blanchon, versão 7)

#include <Arduino.h>
#include <Wire.h>
#include <HX711.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiManager.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <time.h>
#include "credenciais_aws.h"

// ---------------- Pinos ----------------
#define HX_DOUT 19
#define HX_SCK  18
#define OLED_SDA 21
#define OLED_SCL 22
#define BOTAO_VERMELHO 17
#define BOTAO_AZUL     16
#define BOTAO_BRANCO   23

// ---------------- Configurações ----------------
const float FATOR_PADRAO = -449.5854;          // medido com c 205 (24/11/2026)
const float PESO_CALIBRACAO = 205.0;           // peso (g) do objeto usado na calibração pelo botão azul
const char* CLIENT_ID     = "nutriscan-balanca"; // = nome do Thing na AWS
const char* TOPICO_EVENTO = "nutriscan/balanca/evento";
const char* TOPICO_ESTADO = "nutriscan/balanca/estado";
const char* NOME_REDE_CONFIG = "NutriScan-Balanca"; // rede que a ESP cria para configurar o Wi-Fi

// ---------------- Objetos ----------------
HX711 balanca;
Adafruit_SSD1306 display(128, 64, &Wire, -1);
WiFiClientSecure conexaoSegura;           // conexão TLS (criptografada)
PubSubClient mqtt(conexaoSegura);         // cliente MQTT que usa essa conexão
Preferences memoria;                      // memória que não apaga ao desligar

// ---------------- Estado da refeição ----------------
int refeicao = 0;        // número da refeição (fica salvo na memória)
int clique = -1;         // -1 = nenhuma refeição começou ainda
unsigned long sequencia = 0;
String ultimaAcao = "Prato vazio + BRANCO";
float fator = FATOR_PADRAO;   // fator em uso (fica salvo na memória)
int etapaCalibracao = 0;      // 0 = parado, 1 = esperando o objeto de calibração

// ---------------- Botões (definidos aqui em cima para o Arduino IDE enxergar) ----------------
// Cada botão guarda o último estado para detectar o momento em que foi apertado.
struct Botao {
  int pino;
  int ultimoEstado;
  unsigned long ultimaMudanca;
};
Botao vermelho = {BOTAO_VERMELHO, HIGH, 0};
Botao azul     = {BOTAO_AZUL, HIGH, 0};
Botao branco   = {BOTAO_BRANCO, HIGH, 0};

// ---------------- Leitura do peso (média móvel) ----------------
const int N_AMOSTRAS = 10;
float amostras[N_AMOSTRAS];
int posAmostra = 0;
int qtdAmostras = 0;

void limparAmostras() {
  posAmostra = 0;
  qtdAmostras = 0;
}

void lerBalanca() {
  // Só lê quando o HX711 tem um valor novo, assim o loop não fica travado.
  if (!balanca.is_ready()) return;
  amostras[posAmostra] = balanca.get_units(1);
  posAmostra = (posAmostra + 1) % N_AMOSTRAS;   // volta ao início quando chega no fim
  if (qtdAmostras < N_AMOSTRAS) qtdAmostras++;
}

float pesoMedio() {
  if (qtdAmostras == 0) return 0;
  float soma = 0;
  for (int i = 0; i < qtdAmostras; i++) soma += amostras[i];
  float peso = soma / qtdAmostras;
  if (abs(peso) < 0.5) peso = 0;
  return peso;
}

bool pesoEstavel() {
  // Estável = as últimas 10 leituras variam menos de 2 g entre si.
  if (qtdAmostras < N_AMOSTRAS) return false;
  float menor = amostras[0], maior = amostras[0];
  for (int i = 1; i < N_AMOSTRAS; i++) {
    menor = min(menor, amostras[i]);
    maior = max(maior, amostras[i]);
  }
  return (maior - menor) < 2.0;
}

// Espera até 3 s o peso ficar parado (ex.: mão saindo do prato).
bool esperarEstabilizar() {
  unsigned long inicio = millis();
  while (millis() - inicio < 3000) {
    lerBalanca();
    if (pesoEstavel()) return true;
    delay(10);
  }
  return false;
}

// ---------------- Display ----------------
void mostrarMensagem(String titulo, String linha1, String linha2) {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setTextSize(1);
  display.setCursor(0, 0);
  display.println(titulo);
  display.drawLine(0, 10, 127, 10, SSD1306_WHITE);
  display.setCursor(0, 20);
  display.println(linha1);
  display.setCursor(0, 34);
  display.println(linha2);
  display.display();
}

void atualizarDisplay() {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);

  // Linha de cima: refeição/clique e status da AWS
  display.setTextSize(1);
  display.setCursor(0, 0);
  if (clique >= 0) display.printf("Ref %d  Clique %d", refeicao, clique);
  else             display.print("NutriScan");
  display.setCursor(104, 0);
  display.print(mqtt.connected() ? "AWS" : "---");
  display.drawLine(0, 10, 127, 10, SSD1306_WHITE);

  // Meio: peso grande
  display.setTextSize(2);
  display.setCursor(0, 22);
  display.print(pesoMedio(), 1);
  display.print(" g");

  // Embaixo: última ação
  display.setTextSize(1);
  display.setCursor(0, 54);
  display.print(ultimaAcao);
  display.display();
}

// ---------------- MQTT ----------------
void publicarEstado(const char* presenca) {
  JsonDocument doc;
  doc["presenca"] = presenca;
  char buffer[64];
  serializeJson(doc, buffer);
  mqtt.publish(TOPICO_ESTADO, buffer, true);   // true = mensagem RETIDA
}

bool conectarAWS() {
  if (mqtt.connected()) return true;

  // Diagnóstico: o Wi-Fi ainda está conectado?
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi caiu! Tentando reconectar no Wi-Fi...");
    WiFi.reconnect();
    return false;
  }

  Serial.printf("Conectando na AWS IoT Core... (memoria livre: %u bytes) ", ESP.getFreeHeap());
  conexaoSegura.stop();   // fecha qualquer resto da conexão anterior antes de abrir outra

  // Last Will: se a balança cair, a própria AWS publica isso no tópico de estado.
  const char* ultimaVontade = "{\"presenca\":\"offline\"}";
  bool ok = mqtt.connect(CLIENT_ID, TOPICO_ESTADO, 0, true, ultimaVontade);

  if (ok) {
    Serial.println("conectado!");
    bool enviou = mqtt.publish(TOPICO_ESTADO, "{\"presenca\":\"online\"}", true);
    Serial.println(enviou ? "Estado online publicado." : "Falhou ao publicar o estado online.");
  } else {
    // Códigos: -4 tempo esgotado, -3 conexão perdida, -2 falha ao abrir a conexão (rede/TLS),
    //           5 recusado pela AWS (certificado ou policy)
    Serial.printf("falhou, codigo %d\n", mqtt.state());
    char erroTLS[100];
    int codigoTLS = conexaoSegura.lastError(erroTLS, sizeof(erroTLS));
    if (codigoTLS != 0) Serial.printf("   erro TLS %d: %s\n", codigoTLS, erroTLS);
  }
  return ok;
}

bool publicarEvento(const char* acao, float peso, bool estavel) {
  JsonDocument doc;
  doc["acao"] = acao;             // "nova_refeicao" (branco) ou "alimento" (vermelho)
  doc["refeicao"] = refeicao;
  doc["clique"] = clique;
  doc["peso_g"] = round(peso * 10) / 10.0;   // 1 casa decimal
  doc["estavel"] = estavel;
  doc["sequencia"] = ++sequencia;

  char buffer[256];
  serializeJson(doc, buffer);
  bool ok = conectarAWS() && mqtt.publish(TOPICO_EVENTO, buffer);
  Serial.printf("%s -> %s\n", ok ? "ENVIADO" : "FALHOU", buffer);
  return ok;
}

// ---------------- Botões ----------------
// Devolve true só no instante em que o botão é apertado (1 -> 0),
// ignorando o "tremido" do contato nos primeiros 50 ms (debounce).
bool foiApertado(Botao &b) {
  int estado = digitalRead(b.pino);
  if (estado != b.ultimoEstado && millis() - b.ultimaMudanca > 50) {
    b.ultimaMudanca = millis();
    b.ultimoEstado = estado;
    return estado == LOW;
  }
  return false;
}

// BRANCO: tara com o prato vazio e começa uma refeição nova (clique 0).
// A câmera também recebe esse evento e tira a foto de referência do prato vazio.
void acaoTara() {
  mostrarMensagem("Tara", "Tarando...", "Nao toque no prato");
  etapaCalibracao = 0;
  balanca.tare(15);
  limparAmostras();
  refeicao++;
  memoria.putInt("refeicao", refeicao);   // guarda para não repetir o número ao religar
  clique = 0;
  esperarEstabilizar();
  publicarEvento("nova_refeicao", pesoMedio(), pesoEstavel());
  ultimaAcao = "Pronto! Coloque comida";
}

// VERMELHO: registra o alimento que acabou de ser colocado (a câmera tira a foto).
void acaoFoto() {
  if (clique < 0) {
    ultimaAcao = "Aperte BRANCO antes";
    return;
  }
  mostrarMensagem("Foto", "Medindo...", "Tire a mao do prato");
  bool estavel = esperarEstabilizar();
  clique++;
  publicarEvento("alimento", pesoMedio(), estavel);
  ultimaAcao = "Alimento " + String(clique) + " enviado";
}

void salvarFator(float novoFator) {
  fator = novoFator;
  balanca.set_scale(fator);
  memoria.putFloat("fator", fator);   // não precisa calibrar de novo ao religar
  limparAmostras();
  Serial.print("Fator de calibracao: ");
  Serial.println(fator, 4);
}

// AZUL: calibração em 2 toques.
//  1º toque: balança VAZIA  -> faz a tara
//  2º toque: objeto de PESO_CALIBRACAO gramas em cima -> calcula o fator
void acaoCalibrar() {
  if (etapaCalibracao == 0) {
    mostrarMensagem("Calibrar 1/2", "Balanca VAZIA", "Tarando...");
    balanca.tare(15);
    limparAmostras();
    etapaCalibracao = 1;
    ultimaAcao = "Ponha " + String((int)PESO_CALIBRACAO) + "g + AZUL";
  } else {
    mostrarMensagem("Calibrar 2/2", "Lendo o peso...", "");
    double leitura = balanca.get_value(10);   // sinal bruto (sem o fator)
    float novoFator = leitura / PESO_CALIBRACAO;
    if (abs(novoFator) > 0.001) {
      salvarFator(novoFator);
      ultimaAcao = "Calibrado!";
    } else {
      ultimaAcao = "Erro na calibracao";
    }
    etapaCalibracao = 0;
    clique = -1;   // a tara da calibração zerou a balança: comece com BRANCO de novo
  }
}

// ---------------- Comandos pelo Serial (iguais ao código original) ----------------
void lerComandosSerial() {
  if (!Serial.available()) return;
  String comando = Serial.readStringUntil('\n');
  comando.trim();

  if (comando == "t") {
    balanca.tare(15);
    limparAmostras();
    Serial.println("Tara realizada!");
  } else if (comando.startsWith("c ")) {
    float pesoConhecido = comando.substring(2).toFloat();
    if (pesoConhecido > 0) {
      double leitura = balanca.get_value(10);       // sinal bruto (sem o fator)
      float novoFator = leitura / pesoConhecido;
      if (abs(novoFator) > 0.001) {
        salvarFator(novoFator);
      } else {
        Serial.println("Erro: sinal muito pequeno.");
      }
    }
  }
}

// ---------------- Wi-Fi ----------------
void conectarWiFi() {
  WiFiManager wm;

  // Segurar o botão BRANCO ao ligar apaga a rede salva.
  if (digitalRead(BOTAO_BRANCO) == LOW) {
    mostrarMensagem("Wi-Fi", "Apagando rede", "salva...");
    wm.resetSettings();
    delay(1000);
  }

  mostrarMensagem("Wi-Fi", "Conectando...", "Se demorar, conecte o");
  // Se não conseguir entrar na rede salva, a ESP cria a rede NutriScan-Balanca.
  // Conecte o celular nela, abra a página que aparece e escolha o Wi-Fi.
  wm.setAPCallback([](WiFiManager *w) {
    mostrarMensagem("Configurar Wi-Fi", "Conecte o celular", "em NutriScan-Balanca");
    Serial.println("Conecte o celular na rede NutriScan-Balanca para configurar o Wi-Fi.");
  });
  wm.setConfigPortalTimeout(180);   // 3 minutos; depois reinicia e tenta de novo

  if (!wm.autoConnect(NOME_REDE_CONFIG)) {
    Serial.println("Nao conectou no Wi-Fi. Reiniciando...");
    ESP.restart();
  }
  Serial.print("Wi-Fi conectado! IP: ");
  Serial.println(WiFi.localIP());
}

void acertarRelogio() {
  // O TLS precisa da data certa para validar os certificados.
  mostrarMensagem("Relogio", "Buscando hora", "na internet...");
  configTime(-3 * 3600, 0, "pool.ntp.org", "time.google.com");
  time_t agora = time(nullptr);
  unsigned long inicio = millis();
  while (agora < 1700000000 && millis() - inicio < 15000) {   // 1700000000 = nov/2023
    delay(200);
    agora = time(nullptr);
  }
  Serial.println(agora > 1700000000 ? "Hora acertada." : "Nao conseguiu a hora (NTP).");
}

// ======================================================================
void setup() {
  Serial.begin(115200);
  Serial.setTimeout(200);

  pinMode(BOTAO_VERMELHO, INPUT_PULLUP);
  pinMode(BOTAO_AZUL, INPUT_PULLUP);
  pinMode(BOTAO_BRANCO, INPUT_PULLUP);

  Wire.begin(OLED_SDA, OLED_SCL);
  if (!display.begin(SSD1306_SWITCHCAPVCC, 0x3C)) {
    Serial.println("Erro ao iniciar OLED!");
  }

  memoria.begin("nutriscan", false);
  refeicao = memoria.getInt("refeicao", 0);
  fator = memoria.getFloat("fator", FATOR_PADRAO);   // usa o salvo; se não tiver, o padrão

  mostrarMensagem("Balanca", "Iniciando...", "Deixe a balanca vazia");
  balanca.begin(HX_DOUT, HX_SCK);
  balanca.set_scale(fator);
  if (balanca.wait_ready_timeout(2000, 10)) {
    balanca.tare(15);
    Serial.println("Tara concluida!");
  } else {
    Serial.println("HX711 nao respondeu.");
  }

  conectarWiFi();
  acertarRelogio();

  // Entrega as 3 "chaves" para a conexão TLS
  conexaoSegura.setCACert(AWS_ROOT_CA);
  conexaoSegura.setCertificate(AWS_DEVICE_CERT);
  conexaoSegura.setPrivateKey(AWS_PRIVATE_KEY);

  mqtt.setServer(AWS_ENDPOINT, 8883);
  mqtt.setKeepAlive(30);
  mqtt.setBufferSize(512);
  conectarAWS();

  Serial.println("Pronto! Branco = tara/nova refeicao, Vermelho = foto do alimento, Azul = calibrar");
}

unsigned long ultimoDisplay = 0;
unsigned long ultimaTentativa = 0;

void loop() {
  // 1. Mantém a conexão com a AWS (tenta reconectar a cada 5 s se cair)
  static bool estavaConectado = false;
  if (estavaConectado && !mqtt.connected()) {
    // Diagnóstico: mostra por que a conexão caiu
    Serial.printf("Conexao com a AWS caiu! codigo %d, Wi-Fi status %d\n", mqtt.state(), WiFi.status());
  }
  estavaConectado = mqtt.connected();
  if (!mqtt.connected() && millis() - ultimaTentativa > 5000) {
    ultimaTentativa = millis();
    conectarAWS();
  }
  mqtt.loop();   // processa o "estou vivo" (keep alive) do MQTT

  // 2. Lê o peso
  lerBalanca();

  // 3. Botões
  if (foiApertado(branco))   acaoTara();
  if (foiApertado(vermelho)) acaoFoto();
  if (foiApertado(azul))     acaoCalibrar();

  // 4. Comandos do Serial
  lerComandosSerial();

  // 5. Atualiza o display a cada 300 ms
  if (millis() - ultimoDisplay > 300) {
    ultimoDisplay = millis();
    atualizarDisplay();
  }
}
