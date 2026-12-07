// credenciais_aws.exemplo.h  -  MODELO, sem dados reais.
// 1. Copie este arquivo para "credenciais_aws.h" na mesma pasta.
// 2. Troque os valores abaixo pelos do Thing "nutriscan-balanca" (AWS IoT Core > Things).
// O credenciais_aws.h verdadeiro NUNCA deve ir para o repositório (está no .gitignore).
// O Wi-Fi não fica aqui: a placa cria a rede "NutriScan-..." (WiFiManager) para configurar.

#pragma once

// Endpoint da conta: AWS IoT Core > Settings > Device data endpoint
const char AWS_ENDPOINT[] = "xxxxxxxxxxxxxx-ats.iot.us-east-2.amazonaws.com";

// Amazon Root CA 1 (AmazonRootCA1.pem)
static const char AWS_ROOT_CA[] = R"EOF(
-----BEGIN CERTIFICATE-----
COLE AQUI O CONTEUDO DO AmazonRootCA1.pem
-----END CERTIFICATE-----
)EOF";

// Certificado do dispositivo (xxxx-certificate.pem.crt)
static const char AWS_DEVICE_CERT[] = R"EOF(
-----BEGIN CERTIFICATE-----
COLE AQUI O CERTIFICADO DO DISPOSITIVO
-----END CERTIFICATE-----
)EOF";

// Chave privada do dispositivo (xxxx-private.pem.key)
static const char AWS_PRIVATE_KEY[] = R"EOF(
-----BEGIN RSA PRIVATE KEY-----
COLE AQUI A CHAVE PRIVADA DO DISPOSITIVO
-----END RSA PRIVATE KEY-----
)EOF";
