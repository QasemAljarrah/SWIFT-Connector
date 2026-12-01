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

from backend.config import Settings
import psycopg


def import_bic_file(file_path: str, db_settings: Settings | None = None) -> dict:
    settings = db_settings or Settings.from_env()
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"BIC file not found: {path}")

    start_time = time.time()
    conn_str = (
        f"postgresql://{settings.pg_user}:{settings.pg_password or ''}@"
        f"{settings.pg_host}:{settings.pg_port}/{settings.pg_database}"
    )

    print(f"Connecting to database {settings.pg_database} on {settings.pg_host}:{settings.pg_port}...")
    with psycopg.connect(conn_str) as conn:
        with conn.cursor() as cur:
            # 1. Ensure table and indexes exist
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

            print(f"Reading and copying records from {path.name}...")
            cur.execute("TRUNCATE TABLE swift_bic_directory RESTART IDENTITY")

            row_count = 0
            with cur.copy("""
                COPY swift_bic_directory (
                    bic8, branch_code, full_bic, iso_country, institution_name, branch_info,
                    city, country_name, physical_address, location, pob_number, pob_location,
                    subtype, services, extra_info
                ) FROM STDIN
            """) as copy:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    _ = f.readline()  # Skip header
                    for line in f:
                        parts = line.rstrip("\r\n").split("\t")
                        if len(parts) < 16:
                            parts += [""] * (16 - len(parts))

                        bic8 = parts[2].strip()
                        if not bic8:
                            continue
                        branch = parts[3].strip() or "XXX"
                        full_bic = f"{bic8}{branch}"
                        iso_country = bic8[4:6] if len(bic8) >= 6 else ""
                        name = parts[4].strip()[:200]
                        branch_info = parts[5].strip()[:150]
                        city = parts[6].strip()[:100]
                        subtype = parts[7].strip()[:10]
                        services = parts[8].strip()[:50]
                        extra_info = parts[9].strip()[:50]

                        addr_parts = [parts[10].strip(), parts[11].strip(), parts[12].strip(), parts[13].strip()]
                        physical_address = ", ".join([p for p in addr_parts if p])[:300]
                        location = parts[14].strip()[:150]
                        country = parts[15].strip()[:100]

                        pob_num = parts[16].strip()[:50] if len(parts) > 16 else ""
                        pob_loc = parts[17].strip()[:100] if len(parts) > 17 else ""

                        copy.write_row((
                            bic8, branch, full_bic, iso_country, name, branch_info,
                            city, country, physical_address, location, pob_num, pob_loc,
                            subtype, services, extra_info
                        ))
                        row_count += 1

            conn.commit()

            cur.execute("SELECT COUNT(1) FROM swift_bic_directory")
            total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(DISTINCT country_name) FROM swift_bic_directory")
            countries = cur.fetchone()[0]
            cur.execute("SELECT COUNT(1) FROM swift_bic_directory WHERE branch_code = 'XXX'")
            head_offices = cur.fetchone()[0]
            branches = total - head_offices

    elapsed = time.time() - start_time
    stats = {
        "total_records": total,
        "countries": countries,
        "head_offices": head_offices,
        "branches": branches,
        "elapsed_seconds": round(elapsed, 2)
    }
    print(f"Successfully loaded {total:,} BIC records in {elapsed:.2f}s!")
    print(f"Stats: {countries} Countries | {head_offices:,} Head Offices | {branches:,} Branches")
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
