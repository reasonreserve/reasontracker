![EL Regionaalarengu Fond](doc/img/EL_Regionaalarengu_Fond_horisontaalne.jpg)

Reason Tracker / Arujälgija
===========================

Local MCP warning gate and multi-step data-access ledger built on top of the Andmejälgija v3 specification (`server/`). Arujälgija warns the user before an AI agent sends personal data fields to an MCP server or receives excess fields back, lets the user approve or strip fields in both directions, and publishes the resulting book of reasons via Andmejälgija v3 (`/v3/findUsage`, `/v3/disclose`, `/v3/heartbeat`).

### Run locally (quickstart)

Requires [`uv`](https://docs.astral.sh/uv/) (auto-provisions Python 3.12+) or any local Python 3.12+ interpreter — zero external runtime packages, Node, or Docker required:

```sh
make run
# or directly:
cd server && uv sync && uv run reasontracker
```

Then open **http://127.0.0.1:8073/** in your browser:
* **Tabs 1–4:** Interactive MCP warning & field-selection walkthrough (`1. Päring Claude'is` → `2. Luba ja väljad` → `3. MCP päring` → `4. Vastus`), including single-step (`LHV MCP`) and 2-step outbound PII warning (`Partneri Krediidikalkulaator MCP`) scenarios.
* **Tab 5 (`5. Arujälgijas`):** eesti.ee-styled ledger with `Liigne info` / `Keelatud` indicators, multi-step request grouping (`requestId` → `queryGroupId`), standing `Luba alati` consent revocation, and JSON export.
* **Live MCP JSON-RPC 2.0 proxy:** `POST http://127.0.0.1:8073/mcp` (or `/mcp/<server_id>`). External MCP tool calls pause in `PENDING` until approved in the browser UI (set header `X-ReasonTracker-Wait-Ms: 15000` for synchronous hold).

```sh
make test    # run all 25 unit + integration tests
```

Details and environment variables (`REASONTRACKER_HOST`, `REASONTRACKER_PORT`, `REASONTRACKER_UPSTREAMS`): [`server/README.md`](server/README.md).

---

Andmejälgija / Data Tracker (upstream protocol specification)
=====================

> ⚠️ **Teavitus: uus protokoll (v3) on tulekul**
>
> Selles repositooriumis kirjeldatud kasutusteabe esitamise protokoll (v2) on Andmejälgija praegu kasutusel olev protokoll. See jääb esialgu tööle, kuid on plaanis asendada uue protokolliga (v3), mille spetsifikatsioon on saadaval siin:
> * [dumonitor-openapi-v3.yaml](doc/spetsifikatsioonid/dumonitor-openapi-v3.yaml) (findUsage v3 teenuse kirjeldus)
> * X-tee Andmejälgija laiendus [REST-protokollile](doc/spetsifikatsioonid/dumonitor_v3_extension_rest.md) ja [SOAP-protokollile](doc/spetsifikatsioonid/dumonitor_v3_extension_soap.md)
>
> Üleminek on seotud avaliku teabe seaduse muutmise ja sellega seonduvalt teiste seaduste muutmise seaduse eelnõuga, mis loob Andmejälgijaga liidestumise kohustuse. Eelnõu on hetkel menetluses ega ole veel vastu võetud; sellega saab tutvuda [eelnõude infosüsteemis](https://eelnoud.valitsus.ee/main/mount/docList/2c0a18cd-b6f3-4b94-8079-5bfafcd74c40).
>
> **Soovitus:** kui alustate uut liidestumist või planeerite arendusressursse, arvestage juba v3 protokolliga, et vältida topelttööd. Uue protokolli olulisim muudatus: Andmejälgijasse edastab andmesubjektiga seotud päringu logikirjed andmekogu vastutav töötleja, kes andmeid päris.
>
> Küsimuste korral pöörduge: klient@ria.ee

> **Soovid Andmejälgijaga liidestuda?** [Vaata liidestumise protsessi.](#liidestumise-protsess)

### Andmejälgija üldine kirjeldus

Andmejälgija on inimesele suunatud teenus eesti.ee-s, mille eesmärgiks on tagada isikuandmete töötluse läbipaistvus avalikus sektoris. Andmejälgija toetub iga andmekogu võimekusele enda sees toimuvat andmetöötlust logide kujul talletada, et seda hiljem inimesele ehk andmesubjektile eesti.ee-s oleva teenuse kaudu kuvada. 

Arhitektuurselt on tegemist täielikult hajusa süsteemiga, st inimesele kuvatav info pärineb otse Andmejälgija teenuse realiseerinud andmekogust. Eesti.ee teeb kasutaja soovil päringu igasse Andmejälgija teenusesse ning kuvab päringuvastuse ilma salvestamata välja.

![AJ_3](img/aj_model.PNG)

## Liidestumise protsess

Asutustele, kes soovivad riigiportaali andmejälgijaga liidestuda. Sammud 1 kuni 4 ja 6 teeb liidestuv asutus, sammud 5 ja 7 RIA. Taotluse (2) ja lepingu (6) võib käivitada kohe, paralleelselt arendusega.

1.  **Teenuse arendus:** Arendada oma X-tee alamsüsteemi `findUsage` teenus vastavalt [kasutusteabe esitamise protokollile](doc/spetsifikatsioonid/Kasutusteabe_esitamise_protokoll.md). Eelduseks on, et andmekogu logib isikuandmete töötlust; mida logida, kirjeldab [Rakendusjuhend](doc/Rakendusjuhend.md).
2.  **Liitumistaotlus:** Asutuse allkirjaõiguslikul isikul täita ja allkirjastada [andmejälgija liitumistaotlus](doc/Andmej%C3%A4lgija%20liitumistaotlus%20p%C3%B5hi.docx) ning saata see aadressile `klient@ria.ee` või edastada DHX kaudu.
3.  **Ligipääsude avamine:** Anda X-tee turvaserveris `findUsage` teenusele ligipääs järgmistele RIA alamsüsteemidele:
    * `ee-dev/GOV/70006317/datatracker`
    * `ee-test/GOV/70006317/datatracker`
    * `EE/GOV/70006317/datatracker`
    * *Märkus: Toodangu ligipääsu võib avada pärast lepingu sõlmimist, kuid enne päringu toodangusse minekut.*
4.  **Testandmed:** Luua oma testkeskkonna andmekogusse kasutusteabe kirjed (logikirjed) RIA testisiku isikukoodile `60001019906`, nii et `findUsage` teenus `ee-test` X-teel need tagastab. Muu testisiku kasutamine lepitakse eelnevalt RIA-ga kokku.
5.  **Testimine:** RIA teeb `ee-test` X-teel teenusele päringu ja kontrollib, et vastus vastab protokollile. Seejärel lisab RIA teenuse riigiportaali *stage*-keskkonda, kus asutus saab tulemust ise vaadata, logides sisse testisikuna. Stage-keskkonda pääseb ainult lubatud IP-aadressidelt, seega saadab asutus RIA-le IP-aadressid, millelt kontrollitakse.
6.  **Leping:** Sõlmida RIA-ga [andmetöötlusleping](doc/Andmej%C3%A4lgija%20liitumisleping%20p%C3%B5hi.docx). Leping saata aadressile `klient@ria.ee` täidetult, aga allkirjastamata. Lepingu võib käivitada kohe koos liitumistaotlusega (punkt 2).
7.  **Toodang:** Kui teenus on testitud, leping sõlmitud ja toodangu X-tee ligipääs (punkt 3) avatud, lisab RIA teenuse riigiportaali Andmejälgijasse ja see muutub eesti.ee-s inimestele nähtavaks.

### Andmejälgijas kajastuv info

Andmejälgija peab inimesele kuvama infot nii andmekogus lokaalselt toimuvast andmetöötlusest (ametnike-töötajate tegevused isikuandmetega) kui ka ülevaadet sellest, kui andmeid on edastatud mõnele kolmandale osapoolele (üle X-tee teisele riigiasutusele, ettevõttele jm). 

Soovituslik on Andmejälgija funktsionaalsuse peale mõelda juba infosüsteemi projekteerides, arvestades vajadusega süsteemis toimuv andmetöötlus tulevikus inimeste jaoks läbipaistvaks ja arusaadavaks muuta. 

### Andmejälgija funktsionaalsuse loomine infosüsteemile või andmekogule
Oluline on esmalt luua andmekogus toimuvat andmetöötlust kajastav logi. 

Andmetöötlusfaktid (logid) tuleb teha publitseeritavaks X-teel. Selleks on kasutusel standardiseeritud teenus findUsage, mis võimaldab kuvada logi eesti.ee sektsioonis Andmejälgija. X-tee turvaserveris tuleb registreerida asutuse alamsüsteemi pakutav teenus (findUsage), mis väljastab andmejälgija kasutusteabe esitamise protokollile vastavalt logid. X-teel avatava teenuse findUsage spetsifikatsioon on dokumendis "Kasutusteabe esitamise protokoll". Liidestus tuleb teha REST päringu põhjal.

X-tee turvaserveris on vaja ning teenus teha kättesaadavaks riigiportaalile, LIVE keskkonna tunnus EE/GOV/70006317/datatracker. Testkeskkonna tunnus EE-TEST/GOV/70006317/datatracker ja arenduskeskkonna tunnus on EE-DEV/GOV/70006317/datatracker.

Andmejälgida teenuse kasutusele võtmisega seotud juriidilise infoga saad tutvuda dokumendis "Rakendusjuhend".

###  Andmetöötluslepingu sõlmimine RIA ning andmejälgijat kasutava asutuse vahel

Leping sõlmitakse RIA ja andmejälgija teenust pakkuva asutuse vahel.

* Andmejälgijaga liitumislepingu vormi fail on "Andmejälgija liitumislepingu põhi".

###  Taotlus andmejälgija teenuse avamiseks riigiportaalis eesti.ee

Andmekogu omav asutus esitab eesti.ee-le taotluse teenuse avamiseks. Vajalik info:
* Teenuse nimi riigiportaalis (eesti, inglise ja vene keeles); kuvatakse kasutajale dropdown menüüs.
* X-tee alamsüsteemi nimetus, mille vahendusel andmejälgija teenust pakutakse.
* Teenuse sisulise omaniku kontaktandmed (nimi, ametikoht, e-post, asutus). Kontaktisik, kellega võetakse ühendust teenuse osutamist puudutavate üldiste küsimuste korral.
* Teenuse andmekogu spetsiifiline kirjeldus riigiportaalis avaldamiseks (eesti, inglise ja venekeelne variant). Kirjeldus andmekogu inimmõistetavast eesmärgist ning üldine kirjeldus selles toimuvast andmetöötlusest.

* Andmejälgijaga liitumistatoluse vormi fail on "Andmejälgija liitumistaotluse põhi".

### Kontakt ja täpsem info

Liidestumisega seotud küsimuste puhul palume võtta ühendust Riigi Infosüsteemi Ameti kasutajatoega klient@ria.ee.
