"""
Utility script to import official SWIFT BIC Directory TXT files (ISO 9362)
into PostgreSQL table `swift_bic_directory`.
"""

import sys
import time
import argparse
from pathlib import Path

# Add project root to sys.path so backend modules can be imported
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import re
import threading

from backend.config import Settings
import psycopg
from psycopg import sql

BIC8 = re.compile(r"^[A-Z]{6}[A-Z0-9]{2}$")
MAX_BAD_SHARE = 0.05          # more unreadable lines than this: not a BIC directory file
_import_lock = threading.Lock()


class BicFileError(ValueError):
    """The file is not a usable SWIFT BIC directory file (message is shown to the user)."""


def parse_line(line: str) -> tuple | None:
    """One tab-separated BICDIR line -> a database row, or None when it has no valid BIC."""
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) < 18:
        parts += [""] * (18 - len(parts))
    bic8 = parts[2].strip().upper()
    if not BIC8.match(bic8):
        return None
    branch = (parts[3].strip().upper() or "XXX")[:3]
    name = parts[4].strip()[:200]
    if not name:
        return None
    address = ", ".join(p for p in (parts[10].strip(), parts[11].strip(), parts[12].strip(), parts[13].strip()) if p)[:300]
    return (bic8, branch, f"{bic8}{branch}", bic8[4:6], name, parts[5].strip()[:150], parts[6].strip()[:100],
            parts[15].strip()[:100], address, parts[14].strip()[:150], parts[16].strip()[:50], parts[17].strip()[:100],
            parts[7].strip()[:10], parts[8].strip()[:50], parts[9].strip()[:50])


def parse_record(line: str) -> tuple[str, tuple] | None:
    """(modification flag, row). Flags: U unchanged, A added, M modified, D deleted (SWIFTRef)."""
    row = parse_line(line)
    if row is None:
        return None
    flag = line.split("\t", 2)[1].strip().upper()[:1] if "\t" in line else ""
    return (flag if flag in ("U", "A", "M", "D") else "U"), row


def _records(path: Path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        f.readline()  # header
        for line in f:
            record = parse_record(line)
            if record:
                yield record


def check_bic_file(path: Path) -> dict:
    """Read the whole file once before anything is changed: counts, the kind of file (FULL or DELTA)
    and a clear error if it is not a BIC directory file."""
    valid = bad = 0
    flags = {"U": 0, "A": 0, "M": 0, "D": 0}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        header = f.readline()
        if "\t" not in header:
            raise BicFileError("This is not a SWIFT BIC directory file: it must be the tab-separated TXT "
                               "file from SWIFTRef (BICDIR ... FULL ... .txt).")
        for line in f:
            if not line.strip():
                continue
            record = parse_record(line)
            if record:
                valid += 1
                flags[record[0]] += 1
            else:
                bad += 1
    if not valid:
        raise BicFileError("No bank codes (BIC) were found in this file. Check that it is the SWIFTRef BIC directory TXT file.")
    if bad > MAX_BAD_SHARE * (valid + bad):
        raise BicFileError(f"{bad:,} of {valid + bad:,} lines could not be read as bank records, so the file was not "
                           "loaded. Check that it is the SWIFTRef BIC directory TXT file.")
    # A DELTA file lists only changes (no unchanged "U" records); a FULL file lists every bank.
    mode = "delta" if not flags["U"] and (flags["A"] + flags["M"] + flags["D"]) else "full"
    return {"valid_lines": valid, "skipped_lines": bad, "mode": mode, "flags": flags}


def import_bic_file(file_path: str, db_settings: Settings | None = None) -> dict:
    """Replace the BIC directory with the file's records. The file is checked first; the replacement
    runs in one transaction, so a failure leaves the previous directory in place."""
    settings = db_settings or Settings.from_env()
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"BIC file not found: {path}")
    if not _import_lock.acquire(blocking=False):
        raise BicFileError("Another BIC directory file is being loaded. Try again when it has finished.")
    try:
        checked = check_bic_file(path)
        start_time = time.time()
        with psycopg.connect(host=settings.pg_host, port=settings.pg_port, dbname=settings.pg_database,
                             user=settings.pg_user, password=settings.pg_password or None) as conn:
            with conn.cursor() as cur:
                if getattr(settings, "pg_schema", None):
                    cur.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(settings.pg_schema)))
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS swift_bic_directory (
                        bic_id BIGSERIAL PRIMARY KEY,
                        bic8 VARCHAR(8) NOT NULL,
                        branch_code VARCHAR(3) NOT NULL,
                        full_bic VARCHAR(11) NOT NULL,
                        iso_country VARCHAR(2),
                        institution_name VARCHAR(200) NOT NULL,
                        branch_info VARCHAR(150),
                        city VARCHAR(100),
                        country_name VARCHAR(100),
                        physical_address VARCHAR(300),
                        location VARCHAR(150),
                        pob_number VARCHAR(50),
                        pob_location VARCHAR(100),
                        subtype VARCHAR(10),
                        services VARCHAR(50),
                        extra_info VARCHAR(50),
                        created_at TIMESTAMPTZ DEFAULT clock_timestamp()
                    );
                    CREATE INDEX IF NOT EXISTS idx_bic_full ON swift_bic_directory (full_bic);
                    CREATE INDEX IF NOT EXISTS idx_bic8 ON swift_bic_directory (bic8);
                    CREATE INDEX IF NOT EXISTS idx_bic_country ON swift_bic_directory (country_name);
                    CREATE INDEX IF NOT EXISTS idx_bic_iso ON swift_bic_directory (iso_country);
                """)
                columns = ("bic8, branch_code, full_bic, iso_country, institution_name, branch_info, city, country_name, "
                           "physical_address, location, pob_number, pob_location, subtype, services, extra_info")
                changes = {"added": 0, "updated": 0, "deleted": 0}
                if checked["mode"] == "full":
                    # FULL: replace everything; banks flagged D (deleted by SWIFT) are left out.
                    print(f"Reading and copying records from {path.name}...")
                    cur.execute("TRUNCATE TABLE swift_bic_directory RESTART IDENTITY")
                    with cur.copy(f"COPY swift_bic_directory ({columns}) FROM STDIN") as copy:
                        for flag, row in _records(path):
                            if flag != "D":
                                copy.write_row(row)
                else:
                    cur.execute("SELECT EXISTS (SELECT 1 FROM swift_bic_directory)")
                    if not cur.fetchone()[0]:
                        raise BicFileError("This is a DELTA file (changes only) and the BIC directory is empty. "
                                           "Load the FULL file first, then the DELTA files that follow it.")
                    # DELTA: only the changes. D removes a bank; A and M (re)write it.
                    print(f"Applying the changes in {path.name}...")
                    for flag, row in _records(path):
                        cur.execute("DELETE FROM swift_bic_directory WHERE full_bic = %s", (row[2],))
                        existed = cur.rowcount > 0
                        if flag == "D":
                            changes["deleted"] += int(existed)
                            continue
                        cur.execute(f"INSERT INTO swift_bic_directory ({columns}) VALUES "
                                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", row)
                        changes["updated" if existed else "added"] += 1
                cur.execute("SELECT COUNT(1), COUNT(DISTINCT country_name), "
                            "COUNT(1) FILTER (WHERE branch_code = 'XXX') FROM swift_bic_directory")
                total, countries, head_offices = cur.fetchone()
            conn.commit()
    finally:
        _import_lock.release()
    elapsed = time.time() - start_time
    stats = {
        "total_records": total,
        "countries": countries,
        "head_offices": head_offices,
        "branches": total - head_offices,
        "skipped_lines": checked["skipped_lines"],
        "mode": checked["mode"],
        "deleted_in_file": checked["flags"]["D"] if checked["mode"] == "full" else 0,
        "changes": changes if checked["mode"] == "delta" else None,
        "elapsed_seconds": round(elapsed, 2),
    }
    print(f"Successfully loaded {total:,} BIC records in {elapsed:.2f}s!")
    print(f"Stats: {countries} Countries | {head_offices:,} Head Offices | {total - head_offices:,} Branches")
    return stats


if __name__ == "__main__":
    default_path = r"D:\sw\BICDIR2018_20220527_TXT\BICDIR2018_V1_FULL_20220527.txt"
    parser = argparse.ArgumentParser(description="Import SWIFT BIC Directory TXT file into PostgreSQL.")
    parser.add_argument("file", nargs="?", default=default_path, help="Path to BICDIR TXT file")
    args = parser.parse_args()

    try:
        import_bic_file(args.file)
    except Exception as err:
        print(f"Error during import: {err}", file=sys.stderr)
        sys.exit(1)
