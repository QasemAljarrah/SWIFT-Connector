# Test samples: output (O) MT103 and MT700

The same 10 messages as the input (I) samples in the parent folder, as **output** messages: messages
SWIFT delivers to our bank `TESTJOAMAXXX` from the foreign bank. The names, countries, amounts and
expected results are the same.

What differs from the I copies:

- **Block 2** is the output header: `{2:O103` + input time + MIR (input date, sender's logical terminal,
  session, sequence number) + output date and time + priority `}`. Block 1 holds our bank as receiver.
- **New references**: `TSTREF261129O01`…`O05`, `TSTLC261129O06`…`O10`, and new UETRs, so duplicate
  detection does not link them to the I copies.

| File | Type | Expected |
|---|---|---|
| 01_O_MT103_HIT_soleimani_binladen_iran_afghanistan.fin | MT103 | HIT |
| 02_O_MT103_HIT_soleimani_syria.fin | MT103 | HIT |
| 03_O_MT103_HIT_binladen_yemen_iran.fin | MT103 | HIT |
| 04_O_MT103_HIT_alias_spellings_north_korea.fin | MT103 | HIT |
| 05_O_MT103_CLEAN_jordan_germany.fin | MT103 | CLEAN |
| 06_O_MT700_HIT_soleimani_iran.fin | MT700 | HIT |
| 07_O_MT700_HIT_binladen_afghanistan_syria.fin | MT700 | HIT |
| 08_O_MT700_HIT_soleimani_binladen_korea_iran.fin | MT700 | HIT |
| 09_O_MT700_CLEAN_jordan_italy.fin | MT700 | CLEAN |
| 10_O_MT700_CLEAN_jordan_japan.fin | MT700 | CLEAN |

For SFTP tests put them in `2_SWIFT_TO_CORE`: clean ones go to `3_CLEARED_TO_CORE`, hits to `4_ON_HOLD`.
See the parent folder's README for what each message contains.
