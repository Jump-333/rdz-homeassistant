# RDZ per Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![Validate](https://github.com/Jump-333/rdz-homeassistant/actions/workflows/validate.yml/badge.svg)](https://github.com/Jump-333/rdz-homeassistant/actions/workflows/validate.yml)

[English](README.md) · **Italiano**

Comanda da Home Assistant un impianto radiante con centralina **RDZ Wi**: termostati, deumidificazione, rinnovo dell'aria, allarmi e orari settimanali.

- **Locale.** Parla in Modbus con la centralina, senza cloud e senza account.
- **Niente YAML.** La configurazione trova le zone che hanno una sonda e tu dai loro un nome.
- **Conserva le impostazioni.** Se la centralina perde i suoi valori, vengono rimessi a posto.
- **Spiega i problemi.** Una diagnosi integrata dice che cosa non va e che cosa fare.

> [!NOTE]
> È un progetto indipendente, non realizzato né supportato da RDZ. Questa prima versione è stata provata su un solo impianto reale, in inverno e via rete. Raffreddamento, deumidificazione e adattatore USB sono stati provati solo su un simulatore.

## Che cosa serve

| Che cosa | Dettagli |
|---|---|
| Home Assistant | 2026.12 o successivo |
| Centralina | RDZ Wi con scheda Modbus **Kit WI-MB**. La scheda non supporta le versioni `.net` |
| Convertitore | RS485-LAN (Modbus TCP o trasparente) oppure RS485-USB |

Nel menu tecnico della centralina, il supervisore **S1** deve usare il protocollo `ModBus Ext`. Segnati il suo ID (`Num. identif.`, di fabbrica 1) e la velocità (`Vel.`, di fabbrica 19200).

## Installazione

### Con HACS

[![Apri in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Jump-333&repository=rdz-homeassistant&category=integration)

1. Premi il pulsante qui sopra. Oppure, in HACS, apri il menu con i tre puntini, scegli *Custom repositories* (archivi personalizzati) e aggiungi `https://github.com/Jump-333/rdz-homeassistant` come integrazione.
2. Scarica **RDZ**.
3. Riavvia Home Assistant.

### A mano

Copia `custom_components/rdz` in `/config/custom_components/rdz` e riavvia Home Assistant.

## Configurazione

[![Aggiungi l'integrazione](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=rdz)

Se la centralina è già nella sezione `modbus:` del tuo file YAML, prima toglila e riavvia: le due connessioni si annullerebbero le modifiche.

1. Premi il pulsante qui sopra, oppure vai in *Impostazioni > Dispositivi e servizi > Aggiungi integrazione* e scegli **RDZ**.
2. Scegli rete o porta seriale e inserisci i dati del collegamento. In rete, il protocollo viene trovato da solo.
3. Controlla le zone trovate e dai loro un nome. Le temperature di adesso aiutano a riconoscerle.
4. Scegli che cosa fa ogni zona: riscaldamento, raffreddamento, deumidificazione, umidità.
5. Conferma quanti impianti e quante unità di trattamento aria ci sono. Scrivi 0 unità se non c'è il rinnovo dell'aria.

Temperature, zone e orari vengono presi dalla centralina come sono: aggiungere l'integrazione non cambia nulla in casa.

## Da leggere prima: comanda Home Assistant

Contano i valori di Home Assistant. **Quello che si cambia dal pannello RDZ viene rimesso com'era** al controllo successivo, compresi stagione e accensione dell'impianto.

- Una volta all'ora i valori vengono confrontati e quelli diversi corretti. L'intervallo si cambia nelle opzioni.
- Viene rimandato tutto quando si riavvia Home Assistant o la centralina, quando cambia la stagione e quando si accende *Connessione*.

> [!IMPORTANT]
> Prima che qualcuno lavori sulla centralina, spegni **Connessione**. Home Assistant continua a leggere e non scrive nulla. Quando la riaccendi, vengono inviati tutti i valori di Home Assistant.

## Orari

Rinnovo dell'aria e deumidificazione seguono due normali **calendarizzazioni** di Home Assistant. Le crea l'integrazione, con gli orari che la centralina ha già. Si aprono dalla pagina del dispositivo RDZ e si modificano nell'editor settimanale.

- Valgono tutto l'anno.
- Vengono scritte nella centralina, che le segue anche se Home Assistant è spento.
- Ogni giorno può avere fino a 3 fasce, a passi di 15 minuti.
- Una calendarizzazione eliminata viene ricreata con gli ultimi orari. Togliendo l'integrazione spariscono entrambe.

## Entità

### Centralina

| Entità | Tipo | Che cosa fa |
|---|---|---|
| Connessione | `switch` | Spenta: non viene scritto nulla nella centralina |
| Impianto | `switch` | Accende e spegne tutto l'impianto |
| Stagione | `select` | Inverno o estate |
| Rinnovo | `switch` | Acceso: segue l'orario. Spento: fermo, boost compreso |
| Boost | `switch` | Rinnovo sempre attivo, finché non lo spegni |
| Allarme | `binary_sensor` | Acceso con qualunque allarme. L'elenco è nell'attributo `alarms` |
| Rinnovo, Ventilazione, Deumidificazione, Integrazione in funzione | `binary_sensor` | Che cosa sta facendo l'unità di trattamento aria |
| Pompa | `binary_sensor` | Se la pompa sta girando |
| Temperatura di mandata, Temperatura di mandata calcolata | `sensor` | Quella reale e quella voluta |
| Miscelatrice | `sensor` | Quanto è aperta |
| Comunicazione | `binary_sensor` | Se la centralina risponde |
| Valori non allineati | `binary_sensor` | Acceso quando la centralina non tiene un valore. L'elenco è nell'attributo `values` |
| Riallinea ora | `button` | Controlla e rimanda tutto senza aspettare l'ora |

Le entità dell'aria vengono create solo se c'è un'unità di trattamento aria.

### Ogni zona

| Entità | Tipo | Limiti |
|---|---|---|
| Riscaldamento | `climate` | 12-30 °C |
| Raffreddamento | `climate` | 14-30 °C |
| Deumidificazione | `humidifier` | 40-80% |
| Temperatura, Umidità | `sensor` | |

Riscaldamento e raffreddamento sono due termostati separati, presenti tutto l'anno. Quello dell'altra stagione si può preparare in anticipo: resta *inattivo* finché non arriva la sua stagione.

## Esempi

### Un boost che finisce da solo

In *Impostazioni > Automazioni e scenari > Script*, crea uno script in modalità *Riavvia* con tre azioni: accendi **Boost**, attendi 1 ora, spegni **Boost**. In YAML:

```yaml
alias: Boost per 1 ora
mode: restart
sequence:
  - action: switch.turn_on
    target:
      entity_id: switch.rdz_boost
  - delay: "01:00:00"
  - action: switch.turn_off
    target:
      entity_id: switch.rdz_boost
```

### Una notifica per gli allarmi

```yaml
alias: Allarme RDZ
triggers:
  - trigger: state
    entity_id: binary_sensor.rdz_allarme
    to: "on"
actions:
  - action: notify.send_message
    target:
      entity_id: notify.il_tuo_telefono
    data:
      message: "Allarme RDZ: {{ state_attr('binary_sensor.rdz_allarme', 'alarms') }}"
```

I tuoi ID entità possono essere diversi: dipendono dalla lingua di Home Assistant.

## Se qualcosa non va

**Parti dalla diagnosi:** *Impostazioni > Dispositivi e servizi > RDZ*, l'ingranaggio, poi *Diagnosi*. Controlla tutto sul momento e funziona anche se l'integrazione non è partita.

| Problema | Che cosa controllare |
|---|---|
| Collegamento non riuscito | Indirizzo e porta. Molti convertitori accettano una sola connessione: chiudi gli altri programmi che lo usano |
| Il convertitore risponde, RDZ no | ID Modbus e protocollo `ModBus Ext` del supervisore S1 |
| Manca una zona | Vengono proposte solo le zone con una sonda. Le altre si aggiungono dalla pagina dell'integrazione |
| Valori non allineati | Il valore è fuori dai limiti del menu tecnico, oppure un altro programma scrive sulla centralina |
| Una modifica fatta dal pannello sparisce | È voluto: vedi [Comanda Home Assistant](#da-leggere-prima-comanda-home-assistant) |

Anche *Riparazioni* ti avvisa se la centralina non risponde da 15 minuti, se non tiene un valore o se un orario ha troppe fasce.

### Segnalare un problema

Apri una [segnalazione](https://github.com/Jump-333/rdz-homeassistant/issues) e allega il file di *Scarica la diagnostica*, nella pagina del dispositivo RDZ. Non contiene l'indirizzo del convertitore né i nomi delle stanze. Dagli comunque un'occhiata prima di inviarlo: le segnalazioni sono pubbliche.

## Che cosa non c'è

Umidificazione invernale, programmi di temperatura e ferie della centralina, pompe di calore e caldaie.

## Rimuoverla

*Impostazioni > Dispositivi e servizi > RDZ > Elimina*. La centralina va avanti con gli ultimi valori ricevuti.

## Contribuire

Sono utili le prove su altri impianti, soprattutto con raffreddamento, più di un impianto o adattatore USB.

Per provare l'integrazione senza una centralina vera, avvia il simulatore e collegati a `127.0.0.1`, porta 8000:

```bash
python tests/simulator.py --port 8000
```

I test si avviano con `pytest` e richiedono una versione di `pytest-homeassistant-custom-component` fatta per Home Assistant 2026.12 o successivo. I registri sono in [registers.py](custom_components/rdz/registers.py). Per aggiungere una lingua, copia un file di [translations](custom_components/rdz/translations) e traducilo.

## Licenza

Vedi [LICENSE](LICENSE). RDZ è un marchio del suo proprietario, citato solo per dire con che cosa funziona questa integrazione.
