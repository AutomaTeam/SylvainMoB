// Banc d'essai du firmware dans l'emulateur simavr (ATmega328P).
// D2 et D3 sont pilotes en sortie pour generer de vrais fronts sur INT0/INT1.
// Le resultat est verifie par verify_simavr.py a partir de la sortie serie.
#include <Arduino.h>
#include <avr/sleep.h>

#define setup fw_setup
#define loop fw_loop
#include "../../BancPuissance_UNO/BancPuissance_UNO.ino"
#undef setup
#undef loop

static const uint8_t B_MASK = _BV(2);
static const uint8_t R_MASK = _BV(3);

volatile uint16_t fallingD5 = 0;
volatile uint16_t fallingD6 = 0;

ISR(PCINT2_vect) {
  static uint8_t previous = 0xFF;
  uint8_t pins = PIND;
  uint8_t falling = previous & ~pins;
  previous = pins;
  if (falling & _BV(5)) fallingD5++;
  if (falling & _BV(6)) fallingD6++;
}

// Faux MAX6675 : a chaque front descendant de CS (D8) puis de SCK (D9), le bit suivant sort sur SO (D10)
volatile uint16_t simulatedTemp = 0;
volatile int8_t tempBit = 15;

ISR(PCINT0_vect) {
  static uint8_t previous = 0xFF;
  uint8_t pins = PINB;
  uint8_t falling = previous & ~pins;
  previous = pins;
  if (falling & _BV(0)) {
    tempBit = 15;
  } else if ((falling & _BV(1)) && !(pins & _BV(0)) && tempBit > 0) {
    tempBit--;
  }
  if (simulatedTemp & (1U << tempBit)) {
    PORTB |= _BV(2);
  } else {
    PORTB &= ~_BV(2);
  }
}

static void pulse(uint8_t mask, uint16_t widthUs) {
  PORTD &= ~mask;
  delayMicroseconds(widthUs);
  PORTD |= mask;
}

static void runFirmwareFor(uint32_t durationMs) {
  uint32_t start = millis();
  while (millis() - start < durationMs) {
    fw_loop();
  }
}

static void step(const __FlashStringHelper *name) {
  runFirmwareFor(10);
  Serial.print(F("#STEP,"));
  Serial.println(name);
  Serial.flush();
}

static void command(const char *text) {
  char line[32];
  strncpy(line, text, sizeof(line) - 1);
  line[sizeof(line) - 1] = '\0';
  handleCommand(line);
}

void setup() {
  fw_setup();
  PORTD |= B_MASK | R_MASK;
  DDRD |= B_MASK | R_MASK;

  // 1. Cadence normale : 3000 tr/min (20 ms) et rouleau a 100 ms
  step(F("cadence"));
  for (uint8_t i = 0; i < 25; i++) {
    pulse(B_MASK, 150);
    if (i % 5 == 0) {
      pulse(R_MASK, 300);
    }
    runFirmwareFor(20);
  }

  // 2. Anti-rebond : une seconde etincelle 500 us apres doit etre rejetee
  step(F("blanking"));
  runFirmwareFor(20);
  pulse(B_MASK, 100);
  delayMicroseconds(500);
  pulse(B_MASK, 100);
  runFirmwareFor(20);

  // 3. Parasite : front sur D3 deja remonte a l'entree de l'ISR
  step(F("parasite"));
  noInterrupts();
  PORTD &= ~R_MASK;
  PORTD |= R_MASK;
  interrupts();
  runFirmwareFor(20);

  // 4. Commandes de service
  step(F("commandes"));
  command("PING");
  command("SET BB 150");
  command("SET BR 50");      // hors limites
  command("SET BR 150");
  command("NIMPORTEQUOI");
  command("GET");

  // 5. Saturation : 300 impulsions sans vider le tampon -> 44 perdues
  step(F("saturation"));
  runFirmwareFor(5);
  for (uint16_t i = 0; i < 300; i++) {
    pulse(B_MASK, 20);
    delayMicroseconds(300);
  }
  step(F("vidange"));
  runFirmwareFor(1200);

  sendStatus();
  command("RST");
  sendStatus();

  // 6. Autotest : 100 Hz sur D5, 10 Hz sur D6 pendant 1 s
  step(F("autotest"));
  PCMSK2 = _BV(PCINT21) | _BV(PCINT22);
  PCICR |= _BV(PCIE2);
  command("TEST 1000 100");
  runFirmwareFor(1000);
  command("TEST 0 0");
  PCICR &= ~_BV(PCIE2);
  Serial.print(F("#COUNT,"));
  Serial.print(fallingD5);
  Serial.print(',');
  Serial.println(fallingD6);
  Serial.print(F("#IDLE,"));
  Serial.println((DDRD >> 5) & 0x03);

  // 7. Thermocouple : un faux MAX6675 repond 85,25 degres (mot 0x0AA8), puis il est debranche
  step(F("temperature"));
  simulatedTemp = 0x0AA8;
  DDRB |= _BV(2);
  PCMSK0 = _BV(PCINT0) | _BV(PCINT1);
  PCICR |= _BV(PCIE0);
  runFirmwareFor(1200);
  PCICR &= ~_BV(PCIE0);
  DDRB &= ~_BV(2);
  PORTB |= _BV(2);
  runFirmwareFor(600);

  // 8. Sonde lambda : 20 mesures par seconde une fois activee, plus rien apres l'arret
  step(F("lambda"));
  command("SET LA 1");
  runFirmwareFor(1000);
  command("SET LA 0");
  step(F("lambda_off"));
  runFirmwareFor(300);

  // 9. Carte ardyno : D3 a 0 V au repos (555), etincelle = creneau HAUT de 2 ms ; rouleau sur D2
  step(F("ardyno_pose"));  // le front de la mise en place, vu par le cablage classique, reste ici
  PORTD |= B_MASK;
  PORTD &= ~R_MASK;
  runFirmwareFor(20);
  step(F("ardyno"));
  command("SET BB 2000");
  command("SET BR 8000");
  command("SET WI A");
  for (uint8_t i = 0; i < 25; i++) {
    PORTD |= R_MASK;
    delay(2);
    PORTD &= ~R_MASK;
    if (i % 5 == 0) {
      pulse(B_MASK, 300);
    }
    runFirmwareFor(18);
  }
  // Parasite : front montant sur D3 deja retombe a l'entree de l'ISR
  step(F("ardyno_parasite"));
  noInterrupts();
  PORTD |= R_MASK;
  PORTD &= ~R_MASK;
  interrupts();
  runFirmwareFor(20);
  // Autotest : l'etincelle simulee sort sur D5, a 0 V au repos
  step(F("ardyno_autotest"));
  command("TEST 1000 100");
  Serial.print(F("#TESTIDLE,"));
  Serial.println((PORTD >> 5) & 0x03);
  runFirmwareFor(200);
  command("TEST 0 0");
  // 10. D3 qui reste haute : c'etait un aimant devant le capteur d'un cablage classique
  step(F("retour_classique"));
  PORTD |= R_MASK;
  runFirmwareFor(200);
  pulse(R_MASK, 300);
  runFirmwareFor(20);
  // 11. Cablage impose par le PC : D3 haute ne le change plus
  step(F("impose"));
  command("SET WI 1");
  runFirmwareFor(200);
  command("SET WI 2");
  step(F("impose_classique"));
  command("SET WI 0");

  Serial.println(F("#DONE"));
  Serial.flush();
  cli();
  sleep_cpu();
}

void loop() {}
