# Test samples: MT103 and MT700

Ten SWIFT input (I) messages for testing screening, country detection and the BankBI hold/decision flow.
The same messages as output (O) messages are in the `O/` folder.
All BICs, IBANs, accounts and references are **fictitious test values**. Each file has a unique
`:20:` reference (and MT103 a unique UETR), so duplicate detection does not flag them.

| File | Type | Expected | What is in it |
|---|---|---|---|
| 01_MT103_HIT_soleimani_binladen_iran_afghanistan.fin | MT103 | HIT | Ordering OSAMA BIN LADEN (Kabul, Afghanistan) → beneficiary QASEM SOLEIMANI (Tehran, Iran), Iranian IBAN and bank BIC |
| 02_MT103_HIT_soleimani_syria.fin | MT103 | HIT | Jordanian sender → beneficiary QASEM SOLEIMANI (Damascus, Syria), Syrian bank BIC |
| 03_MT103_HIT_binladen_yemen_iran.fin | MT103 | HIT | Ordering OSAMA BIN LADEN (Sanaa, Yemen) → company in Bandar Abbas, Iran, Iranian IBAN |
| 04_MT103_HIT_alias_spellings_north_korea.fin | MT103 | HIT | Alias spellings QASSEM SULEIMANI → USAMA BIN LADIN (Pyongyang, North Korea), tests fuzzy matching |
| 05_MT103_CLEAN_jordan_germany.fin | MT103 | CLEAN | Amman office furniture company → Berlin auto parts company |
| 06_MT700_HIT_soleimani_iran.fin | MT700 | HIT | Jordanian applicant, beneficiary QASEM SOLEIMANI (Tehran, Iran), loading port Bandar Abbas |
| 07_MT700_HIT_binladen_afghanistan_syria.fin | MT700 | HIT | Applicant OSAMA BIN LADEN (Kabul, Afghanistan), Syrian beneficiary, loading port Latakia |
| 08_MT700_HIT_soleimani_binladen_korea_iran.fin | MT700 | HIT | Applicant QASEM SOLEIMANI (Tehran, Iran), beneficiary OSAMA BIN LADEN (Pyongyang, North Korea) |
| 09_MT700_CLEAN_jordan_italy.fin | MT700 | CLEAN | Jordanian medical supplies importer ← Milan ceramics exporter |
| 10_MT700_CLEAN_jordan_japan.fin | MT700 | CLEAN | Jordanian auto parts importer ← Osaka machine tools exporter |

## Notes

- Use them on **Message Screening** (load the file) or drop them in the SFTP `1_CORE_TO_SWIFT` folder.
  All are input (`I`) messages from the test bank `TESTJOAMAXXX`.
- With the current settings MT103 has the country check **on** and MT700 has it **off**; in MT700 the
  high-risk countries are still in the screened applicant/beneficiary addresses.
- "Clean" means no sanctioned names or high-risk countries; screening is fuzzy, so a clean message can
  still produce a low-score match depending on the minimum score and the watchlists.
- Re-sending the same file twice will be flagged by duplicate detection (same reference and content).
