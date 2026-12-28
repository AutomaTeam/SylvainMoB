/*
 * BANC DE PUISSANCE MOBYLETTE - Firmware d'acquisition pour Arduino UNO
 * ---------------------------------------------------------------------
 * Role : horodater les impulsions des capteurs et les envoyer au PC.
 * Aucun calcul de regime, couple ou puissance ici : tout est fait sur le PC.
 *
 * Deux cablages, reconnus au demarrage (voir detectWiring) ou imposes par le PC :
 *
 * Carte ardyno (2STROKESTUFFING) enfichee sur l'UNO R3 ou R4 :
 *   D2 (INT0)  <- bornier Roller RPM, rappel 1k au 5 V : front DESCENDANT au passage de l'aimant
 *   D3 (INT1)  <- sortie du 555 (Cap ou Hall Engine RPM) : 0 V au repos, front MONTANT a l'etincelle,
 *                 le creneau dure environ 2 ms
 *   Autotest : relier D5 a D3 et D6 a D2.
 *
 * Cablage classique :
 *   D2 (INT0)  <- sortie optocoupleur PC817 (etincelle bougie)
 *   D3 (INT1)  <- capteur NJK-5002C via pont diviseur 3,3k / 2,2k (rouleau)
 *   D5         -> sortie autotest bougie   (relier a D2 pour l'autotest)
 *   D6         -> sortie autotest rouleau  (relier a D3 pour l'autotest)
 *                 Hors autotest, D5 et D6 restent en haute impedance.
 *   D13        -> LED : clignote a chaque impulsion recue
 *   A4 / A5    <- capteur d'air BME280 ou BMP280 en I2C (facultatif)
 *   D8 / D9 / D10 -> CS, SCK et <- SO d'un module MAX6675 (thermocouple moteur, facultatif)
 *   A0         <- sortie analogique 0-5 V d'un controleur de sonde lambda large bande (facultatif)
 *
 * Lignes envoyees au PC (115200 bauds) :
 *   B,12345678                        impulsion bougie (temps en microsecondes)
 *   R,12345890                        impulsion rouleau
 *   S,uptimeUs,nB,nR,rejB,rejR,perdus,maxTampon     etat, toutes les 500 ms
 *   #READY,... #PONG #OK,... #ERR,... #CFG,...      messages de service
 *   #HW,<carte>,<cablage>,<choix>,<indice>          carte R3, R4, R4M (Minima) ou R4W (WiFi) ;
 *                                                   ARDYNO ou CLASSIC ; AUTO ou FORCE ; indice : 2 = ardyno
 *                                                   confirmee par A0, 1 = D3 seule, 0 = D3 au niveau haut
 *   #AIRCAL,<hex> #AIR,<hex> #AIR,absent            capteur d'air, mesures brutes
 *   #TEMP,<hex> #TEMP,absent                         thermocouple : mot brut du MAX6675, toutes les 500 ms
 *   L,12345678,4096                                  lambda : temps, somme de 8 lectures de A0 (20 par s)
 *
 * Commandes recues du PC (une par ligne) :
 *   PING                 repond #PONG,<version>
 *   GET                  renvoie la configuration (et les coefficients du capteur d'air)
 *   SET BB <us>          anti-rebond bougie  (100 a 60000 us)
 *   SET BR <us>          anti-rebond rouleau (100 a 60000 us)
 *   SET WI A / 1 / 0     cablage : detection automatique, ardyno impose, classique impose
 *   RST                  remet les compteurs a zero
 *   TEST <hzB> <hzR>     autotest sur D5/D6 en dixiemes de Hz (0 0 = arret)
 *   SET LA 1 / SET LA 0  envoi de la sonde lambda (A0 en l'air ne donne que du bruit : arret par defaut)
 */

#if defined(ARDUINO_ARCH_RENESAS_UNO) || defined(ARDUINO_ARCH_RENESAS)
#define BANC_R4
#include <Wire.h>
const uint8_t PIN_BUTTON = 4;
volatile bool rollerEvent[256];

static void pollButton() {
  static int previous = HIGH, stable = HIGH;
  static uint32_t changed = 0;
  static bool armed = false;
  int level = digitalRead(PIN_BUTTON);
  uint32_t now = millis();
  if (level != previous) {
    previous = level;
    changed = now;
  }
  if (now - changed < 40) return;
  if (level == HIGH) armed = true;
  if (level != stable && level == LOW && armed && Serial) Serial.println("#BUTTON");
  stable = level;
}
#endif

#define FIRMWARE_VERSION "2.4"

const uint32_t SERIAL_BAUD = 115200;

const uint8_t PIN_INT0 = 2;  // bougie en cablage classique, rouleau avec l'ardyno
const uint8_t PIN_INT1 = 3;  // rouleau en cablage classique, bougie (sortie du 555) avec l'ardyno
const uint8_t PIN_TEST_BOUGIE = 5;
const uint8_t PIN_TEST_ROULEAU = 6;
const uint8_t PIN_ACTIVITY_LED = 13;
const uint8_t PIN_TEMP_CS = 8;
const uint8_t PIN_TEMP_SCK = 9;
const uint8_t PIN_TEMP_SO = 10;
const uint8_t PIN_LAMBDA = A0;

// Valeurs du cahier des charges
const uint32_t BLANKING_BOUGIE_US = 2000;
const uint32_t BLANKING_ROULEAU_US = 8000;

const uint32_t BLANKING_MIN_US = 100;
const uint32_t BLANKING_MAX_US = 60000;
const uint32_t STATUS_PERIOD_MS = 500;
const uint8_t LED_FLASH_MS = 20;

// Tampon circulaire de 256 elements : un index 8 bits reboucle tout seul.
// micros() ayant une resolution de 4 us sur UNO, ses 2 bits de poids faible
// valent toujours 0 : le bit 0 porte le type d'impulsion, ce qui economise
// 256 octets de RAM sans perdre de precision.
const uint32_t EVENT_ROULEAU_BIT = 1UL;
volatile uint32_t eventBuffer[256];
volatile uint8_t bufferHead = 0;
volatile uint8_t bufferTail = 0;

volatile uint32_t blankingBougieUs = BLANKING_BOUGIE_US;
volatile uint32_t blankingRouleauUs = BLANKING_ROULEAU_US;
volatile uint32_t lastBougieUs = 0;
volatile uint32_t lastRouleauUs = 0;

// Cablage en service
volatile bool ardyno = false;
bool wiringForced = false;   // impose par le PC : plus de detection
uint8_t wiringEvidence = 0;  // 2 : D3 et A0 concordent, 1 : D3 seule, 0 : D3 au niveau haut
uint32_t lastD3LowMs = 0;

// Compteurs ecrits dans les ISR
volatile uint32_t rejectedBougie = 0;
volatile uint32_t rejectedRouleau = 0;
volatile uint32_t lostEvents = 0;
volatile uint8_t maxBufferUse = 0;

// Compteurs ecrits dans loop() : lignes reellement envoyees au PC.
// Le PC les compare a ce qu'il a recu pour detecter une perte sur la liaison.
uint32_t sentBougie = 0;
uint32_t sentRouleau = 0;

uint32_t lastStatusMs = 0;
uint32_t lastAirMs = 0;
uint8_t airAddress = 0;  // adresse I2C du capteur d'air, 0 s'il est absent
const uint32_t AIR_PERIOD_MS = 2000;
uint32_t lastEventMs = 0;

// Thermocouple : le MAX6675 convertit en 220 ms, une lecture toutes les 500 ms lui laisse le temps
const uint32_t TEMP_PERIOD_MS = 500;
uint32_t lastTempMs = 0;
bool tempPresent = false;

// Sonde lambda : 20 mesures par seconde, chacune moyennee sur 8 lectures
const uint32_t LAMBDA_PERIOD_MS = 50;
uint32_t lastLambdaMs = 0;
bool lambdaEnabled = false;

uint32_t testPeriodBougieUs = 0;
uint32_t testPeriodRouleauUs = 0;
uint32_t nextTestBougieUs = 0;
uint32_t nextTestRouleauUs = 0;

char commandBuffer[32];
uint8_t commandLength = 0;

static inline void pushEvent(uint32_t packedEvent, bool roller) {
  uint8_t head = bufferHead;
  uint8_t next = head + 1;
  if (next == bufferTail) {
    lostEvents++;
    return;
  }
#ifdef BANC_R4
  // Sur R4 chaque bit du temps compte, stocker le canal a part.
  rollerEvent[head] = roller;
#else
  if (roller) packedEvent |= EVENT_ROULEAU_BIT;
#endif
  eventBuffer[head] = packedEvent;
  bufferHead = next;

  uint8_t used = next - bufferTail;
  if (used > maxBufferUse) {
    maxBufferUse = used;
  }
}

void isrBougie() {
  uint32_t now = micros();
  // Le 555 de l'ardyno tient son creneau 2 ms : s'il est deja retombe, c'est un parasite.
  if (ardyno && digitalRead(PIN_INT1) == LOW) {
    rejectedBougie++;
    return;
  }
  if ((uint32_t)(now - lastBougieUs) < blankingBougieUs) {
    rejectedBougie++;
    return;
  }
  lastBougieUs = now;
  pushEvent(now, false);
}

void isrRouleau() {
  uint32_t now = micros();
  // Une vraie impulsion du capteur dure au moins 100 us : si la broche est
  // deja remontee en entrant dans l'ISR, c'est un parasite d'allumage.
  if (digitalRead(ardyno ? PIN_INT0 : PIN_INT1) == HIGH) {
    rejectedRouleau++;
    return;
  }
  if ((uint32_t)(now - lastRouleauUs) < blankingRouleauUs) {
    rejectedRouleau++;
    return;
  }
  lastRouleauUs = now;
  pushEvent(now, true);
}

static void sendReady() {
  Serial.print(F("#READY,BancPuissance_UNO,"));
  Serial.print(F(FIRMWARE_VERSION));
  Serial.print(',');
  Serial.println(SERIAL_BAUD);
}

static void sendHardware() {
#if defined(ARDUINO_MINIMA) || defined(ARDUINO_UNOR4_MINIMA)
  Serial.print(F("#HW,R4M,"));
#elif defined(ARDUINO_UNOWIFIR4) || defined(ARDUINO_UNOR4_WIFI)
  Serial.print(F("#HW,R4W,"));
#elif defined(BANC_R4)
  Serial.print(F("#HW,R4,"));
#else
  Serial.print(F("#HW,R3,"));
#endif
  Serial.print(ardyno ? F("ARDYNO,") : F("CLASSIC,"));
  Serial.print(wiringForced ? F("FORCE,") : F("AUTO,"));
  Serial.println(wiringEvidence);
}

// ---- Cablage : ardyno ou classique ---------------------------------------

static void applyWiring(bool useArdyno) {
  detachInterrupt(digitalPinToInterrupt(PIN_INT0));
  detachInterrupt(digitalPinToInterrupt(PIN_INT1));
  ardyno = useArdyno;
  lastD3LowMs = millis();
  if (useArdyno) {
    attachInterrupt(digitalPinToInterrupt(PIN_INT0), isrRouleau, FALLING);
    attachInterrupt(digitalPinToInterrupt(PIN_INT1), isrBougie, RISING);
  } else {
    attachInterrupt(digitalPinToInterrupt(PIN_INT0), isrBougie, FALLING);
    attachInterrupt(digitalPinToInterrupt(PIN_INT1), isrRouleau, FALLING);
  }
}

// Le 555 de l'ardyno tient D3 a 0 V, sauf 2 ms par etincelle. En cablage classique, D3 est au
// niveau haut, sauf si un aimant est arrete devant le capteur du rouleau : ce cas est rattrape
// par watchWiring(). Certaines ardyno ont aussi un pont diviseur vers la masse sur A0.
// La lecture est passive : aucune broche n'est pilotee.
static bool detectWiring() {
  uint8_t low = 0;
  for (uint8_t i = 0; i < 100; i++) {
    if (digitalRead(PIN_INT1) == LOW) low++;
    delayMicroseconds(600);
  }
  wiringEvidence = 0;
  if (low > 50) {
    pinMode(PIN_LAMBDA, INPUT_PULLUP);
    delay(2);
    wiringEvidence = digitalRead(PIN_LAMBDA) == LOW ? 2 : 1;
    pinMode(PIN_LAMBDA, INPUT);
  }
  return wiringEvidence != 0;
}

// Ardyno reconnue par D3 seule, puis D3 haute plus de 50 ms : un creneau du 555 n'en dure que 2.
// C'etait donc un cablage classique avec un aimant arrete devant le capteur.
static void watchWiring(uint32_t nowMs) {
  if (!ardyno || wiringForced || wiringEvidence != 1) return;
  if (digitalRead(PIN_INT1) == LOW) {
    lastD3LowMs = nowMs;
  } else if ((uint32_t)(nowMs - lastD3LowMs) > 50) {
    wiringEvidence = 0;
    applyWiring(false);
    sendHardware();
  }
}

static void sendConfig() {
  noInterrupts();
  uint32_t blankB = blankingBougieUs;
  uint32_t blankR = blankingRouleauUs;
  interrupts();
  Serial.print(F("#CFG,"));
  Serial.print(blankB);
  Serial.print(',');
  Serial.println(blankR);
}

static void sendStatus() {
  noInterrupts();
  uint32_t rejB = rejectedBougie;
  uint32_t rejR = rejectedRouleau;
  uint32_t lost = lostEvents;
  uint8_t maxUse = maxBufferUse;
  interrupts();

  Serial.print(F("S,"));
  Serial.print(micros());
  Serial.print(',');
  Serial.print(sentBougie);
  Serial.print(',');
  Serial.print(sentRouleau);
  Serial.print(',');
  Serial.print(rejB);
  Serial.print(',');
  Serial.print(rejR);
  Serial.print(',');
  Serial.print(lost);
  Serial.print(',');
  Serial.println(maxUse);
}

static void resetCounters() {
  noInterrupts();
  rejectedBougie = 0;
  rejectedRouleau = 0;
  lostEvents = 0;
  maxBufferUse = 0;
  interrupts();
  sentBougie = 0;
  sentRouleau = 0;
}

static bool setBlanking(volatile uint32_t &target, const char *text) {
  long value = atol(text);
  if (value < (long)BLANKING_MIN_US || value > (long)BLANKING_MAX_US) {
    return false;
  }
  noInterrupts();
  target = (uint32_t)value;
  interrupts();
  return true;
}

// hzX10 : frequence en dixiemes de Hz (15 = 1,5 Hz), 0 = arret
static uint32_t testPeriodFromTenthHz(long hzX10) {
  if (hzX10 <= 0) {
    return 0;
  }
  return 10000000UL / (uint32_t)hzX10;
}

// ---- Capteur d'air facultatif -------------------------------------------
#ifdef BANC_R4
static bool airRead(uint8_t reg, uint8_t *buffer, uint8_t count) {
  Wire.beginTransmission(airAddress);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(airAddress, count) != count) return false;
  for (uint8_t i = 0; i < count; ++i) buffer[i] = Wire.read();
  return true;
}

static bool airWrite(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(airAddress);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}
#else
// I2C pilote directement, sans la bibliotheque Wire : elle consommerait plus de
// 200 octets de RAM. Chaque attente est bornee : un bus en panne ne fige jamais le banc.

static bool twiWait() {
  for (uint16_t n = 1; n != 0; n++) {
    if (TWCR & _BV(TWINT)) {
      return true;
    }
  }
  return false;
}

static bool twiStart(uint8_t addressRw) {
  TWCR = _BV(TWINT) | _BV(TWSTA) | _BV(TWEN);
  if (!twiWait()) {
    return false;
  }
  uint8_t status = TWSR & 0xF8;
  if (status != 0x08 && status != 0x10) {
    return false;
  }
  TWDR = addressRw;
  TWCR = _BV(TWINT) | _BV(TWEN);
  if (!twiWait()) {
    return false;
  }
  status = TWSR & 0xF8;
  return status == 0x18 || status == 0x40;
}

static bool twiWrite(uint8_t value) {
  TWDR = value;
  TWCR = _BV(TWINT) | _BV(TWEN);
  return twiWait() && (TWSR & 0xF8) == 0x28;
}

static uint8_t twiRead(bool ack) {
  TWCR = _BV(TWINT) | _BV(TWEN) | (ack ? _BV(TWEA) : 0);
  twiWait();
  return TWDR;
}

static void twiStop() {
  TWCR = _BV(TWINT) | _BV(TWEN) | _BV(TWSTO);
  for (uint16_t n = 1; n != 0 && (TWCR & _BV(TWSTO)); n++) {
  }
}

static bool airRead(uint8_t reg, uint8_t *buffer, uint8_t count) {
  bool ok = twiStart(airAddress << 1) && twiWrite(reg) && twiStart((airAddress << 1) | 1);
  for (uint8_t i = 0; ok && i < count; i++) {
    buffer[i] = twiRead(i + 1 < count);
  }
  twiStop();
  return ok;
}

static bool airWrite(uint8_t reg, uint8_t value) {
  bool ok = twiStart(airAddress << 1) && twiWrite(reg) && twiWrite(value);
  twiStop();
  return ok;
}
#endif

static void printHex(const uint8_t *buffer, uint8_t count) {
  for (uint8_t i = 0; i < count; i++) {
    if (buffer[i] < 16) {
      Serial.print('0');
    }
    Serial.print(buffer[i], HEX);
  }
  Serial.println();
}

static void sendAirCalibration() {
  uint8_t calibration[24];
  if (airAddress != 0 && airRead(0x88, calibration, sizeof(calibration))) {
    Serial.print(F("#AIRCAL,"));
    printHex(calibration, sizeof(calibration));
  }
}

static void sendAirReading() {
  uint8_t raw[6];
  if (airRead(0xF7, raw, sizeof(raw))) {
    Serial.print(F("#AIR,"));
    printHex(raw, sizeof(raw));
  }
}

static void airSetup() {
#ifdef BANC_R4
  Wire.begin();
#else
  pinMode(SDA, INPUT_PULLUP);
  pinMode(SCL, INPUT_PULLUP);
  TWSR = 0;
  TWBR = 72;  // 100 kHz a 16 MHz
#endif
  const uint8_t addresses[] = {0x76, 0x77};
  for (uint8_t i = 0; i < sizeof(addresses); i++) {
    airAddress = addresses[i];
    uint8_t chipId = 0;
    // 0x60 : BME280, 0x58 : BMP280. Temperature et pression suffisent.
    if (airRead(0xD0, &chipId, 1) && (chipId == 0x60 || chipId == 0x58)) {
      airWrite(0xF4, 0x27);  // temperature et pression x1, mesure continue
      airWrite(0xF5, 0xA0);  // une mesure par seconde
      sendAirCalibration();
      return;
    }
  }
  airAddress = 0;
#ifndef BANC_R4
  TWCR = 0;
#endif
  Serial.println(F("#AIR,absent"));
}

// ---- Thermocouple MAX6675 (facultatif) ----------------------------------
// Liaison SPI en lecture seule, pilotee a la main : 16 bits, ~350 us, interruptions actives.
// Sans module, SO reste tire au +5 V et le mot vaut 0xFFFF (le bit 1 d'un vrai MAX6675 vaut toujours 0).

static uint16_t readMax6675() {
  uint16_t value = 0;
  digitalWrite(PIN_TEMP_CS, LOW);
  delayMicroseconds(10);
  for (int8_t bit = 15; bit >= 0; bit--) {
    digitalWrite(PIN_TEMP_SCK, LOW);
    delayMicroseconds(10);
    if (digitalRead(PIN_TEMP_SO) == HIGH) {
      value |= (uint16_t)1 << bit;
    }
    digitalWrite(PIN_TEMP_SCK, HIGH);
    delayMicroseconds(10);
  }
  digitalWrite(PIN_TEMP_SCK, LOW);
  digitalWrite(PIN_TEMP_CS, HIGH);
  return value;
}

static void sendTemperature(bool announceAbsent) {
  uint16_t raw = readMax6675();
  if (raw == 0xFFFF) {
    if (tempPresent || announceAbsent) {
      Serial.println(F("#TEMP,absent"));
    }
    tempPresent = false;
    return;
  }
  tempPresent = true;
  uint8_t bytes[2] = {(uint8_t)(raw >> 8), (uint8_t)(raw & 0xFF)};
  Serial.print(F("#TEMP,"));
  printHex(bytes, 2);
}

static void tempSetup() {
  pinMode(PIN_TEMP_CS, OUTPUT);
  digitalWrite(PIN_TEMP_CS, HIGH);
  pinMode(PIN_TEMP_SCK, OUTPUT);
  digitalWrite(PIN_TEMP_SCK, LOW);
  pinMode(PIN_TEMP_SO, INPUT_PULLUP);
  sendTemperature(true);
}

// ---- Sonde lambda sur A0 (facultative) -----------------------------------

static void sendLambda() {
  uint16_t sum = 0;
  for (uint8_t i = 0; i < 8; i++) {
    sum += analogRead(PIN_LAMBDA);
  }
  Serial.print(F("L,"));
  Serial.print(micros());
  Serial.print(',');
  Serial.println(sum);
}

// Au repos, les sorties d'autotest sont en haute impedance : un fil oublie entre
// D5 et D2 ne peut pas se battre avec le capteur.
static void setTestOutput(uint8_t pin, bool active, uint8_t idle) {
  if (active) {
    digitalWrite(pin, idle);
    pinMode(pin, OUTPUT);
  } else {
    pinMode(pin, INPUT);
  }
}

static void handleCommand(char *line) {
  if (strcmp(line, "PING") == 0) {
    Serial.print(F("#PONG,"));
    Serial.println(F(FIRMWARE_VERSION));
  } else if (strcmp(line, "GET") == 0) {
    sendConfig();
    sendHardware();
    sendAirCalibration();
  } else if (strncmp(line, "SET WI ", 7) == 0 && line[7] != '\0' && line[8] == '\0' && strchr("A01", line[7])) {
    wiringForced = line[7] != 'A';
    bool wanted = line[7] == '1';
    if (wiringForced) {
      wiringEvidence = 0;
    } else {
      wanted = detectWiring();
    }
    if (wanted != ardyno) {
      applyWiring(wanted);
    }
    sendHardware();
  } else if (strcmp(line, "RST") == 0) {
    resetCounters();
    Serial.println(F("#OK,RST"));
  } else if (strncmp(line, "SET BB ", 7) == 0) {
    if (setBlanking(blankingBougieUs, line + 7)) {
      sendConfig();
    } else {
      Serial.println(F("#ERR,BB"));
    }
  } else if (strncmp(line, "SET BR ", 7) == 0) {
    if (setBlanking(blankingRouleauUs, line + 7)) {
      sendConfig();
    } else {
      Serial.println(F("#ERR,BR"));
    }
  } else if (strcmp(line, "SET LA 1") == 0 || strcmp(line, "SET LA 0") == 0) {
    lambdaEnabled = line[7] == '1';
    Serial.println(lambdaEnabled ? F("#OK,LA,1") : F("#OK,LA,0"));
  } else if (strncmp(line, "TEST ", 5) == 0) {
    char *separator = strchr(line + 5, ' ');
    if (separator == NULL) {
      Serial.println(F("#ERR,TEST"));
      return;
    }
    *separator = '\0';
    testPeriodBougieUs = testPeriodFromTenthHz(atol(line + 5));
    testPeriodRouleauUs = testPeriodFromTenthHz(atol(separator + 1));
    setTestOutput(PIN_TEST_BOUGIE, testPeriodBougieUs != 0, ardyno ? LOW : HIGH);
    setTestOutput(PIN_TEST_ROULEAU, testPeriodRouleauUs != 0, HIGH);
    nextTestBougieUs = micros();
    nextTestRouleauUs = micros();
    Serial.println(F("#OK,TEST"));
  } else {
    Serial.println(F("#ERR,CMD"));
  }
}

static void readCommands() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      commandBuffer[commandLength] = '\0';
      if (commandLength > 0) {
        handleCommand(commandBuffer);
      }
      commandLength = 0;
    } else if (commandLength < sizeof(commandBuffer) - 1) {
      commandBuffer[commandLength++] = c;
    }
  }
}

static inline void pulseIfDue(uint8_t pin, uint32_t period, uint32_t &next, uint8_t idle) {
  if (period != 0 && (int32_t)(micros() - next) >= 0) {
    next += period;
    digitalWrite(pin, idle == HIGH ? LOW : HIGH);
    delayMicroseconds(150);
    digitalWrite(pin, idle);
  }
}

void setup() {
  pinMode(PIN_INT0, INPUT_PULLUP);
  pinMode(PIN_INT1, INPUT_PULLUP);
  pinMode(PIN_ACTIVITY_LED, OUTPUT);

#ifdef BANC_R4
  analogReadResolution(10);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
#endif
  Serial.begin(SERIAL_BAUD);
  delay(20);  // le 555 peut lancer un creneau a la mise sous tension
  applyWiring(detectWiring());
#ifndef BANC_R4
  sendReady();
  sendConfig();
  sendHardware();
  airSetup();
#endif
  tempSetup();
}

void loop() {
#ifdef BANC_R4
  static bool online = false;
  pollButton();
  if (!Serial) {
    online = false;
    bufferTail = bufferHead;
    return;
  }
  if (!online) {
    online = true;
    if (!wiringForced) {
      bool found = detectWiring();
      if (found != ardyno) applyWiring(found);
    }
    sendReady();
    sendConfig();
    sendHardware();
    airSetup();
  }
#endif
  // L'envoi d'une ligne peut bloquer si le tampon serie est plein, mais les
  // ISR continuent d'horodater : le tampon circulaire absorbe l'attente.
  if (bufferTail != bufferHead) {
    uint8_t tail = bufferTail;
    uint32_t packedEvent = eventBuffer[tail];
#ifdef BANC_R4
    bool isRouleau = rollerEvent[tail];
#else
    bool isRouleau = (packedEvent & EVENT_ROULEAU_BIT) != 0;
    packedEvent &= ~EVENT_ROULEAU_BIT;
#endif
    bufferTail = tail + 1;
    Serial.print(isRouleau ? 'R' : 'B');
    Serial.print(',');
    Serial.println(packedEvent);

    if (isRouleau) {
      sentRouleau++;
    } else {
      sentBougie++;
    }
    lastEventMs = millis();
  }

  uint32_t nowMs = millis();
  if ((uint32_t)(nowMs - lastStatusMs) >= STATUS_PERIOD_MS) {
    lastStatusMs = nowMs;
    sendStatus();
  }

  digitalWrite(PIN_ACTIVITY_LED, (uint32_t)(nowMs - lastEventMs) < LED_FLASH_MS ? HIGH : LOW);

  watchWiring(nowMs);

  pulseIfDue(PIN_TEST_BOUGIE, testPeriodBougieUs, nextTestBougieUs, ardyno ? LOW : HIGH);
  pulseIfDue(PIN_TEST_ROULEAU, testPeriodRouleauUs, nextTestRouleauUs, HIGH);

  if (airAddress != 0 && (uint32_t)(nowMs - lastAirMs) >= AIR_PERIOD_MS) {
    lastAirMs = nowMs;
    sendAirReading();
  }

  if ((uint32_t)(nowMs - lastTempMs) >= TEMP_PERIOD_MS) {
    lastTempMs = nowMs;
    sendTemperature(false);
  }

  if (lambdaEnabled && (uint32_t)(nowMs - lastLambdaMs) >= LAMBDA_PERIOD_MS) {
    lastLambdaMs = nowMs;
    sendLambda();
  }

  readCommands();
}
