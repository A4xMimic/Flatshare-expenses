"""
Run once to stand up a working demo:
    cd backend && python3 scripts/seed_and_import.py

Creates the SQLite DB, seeds the Aisha/Rohan/Priya/Meera/Dev/Sam group with
their real membership timeline, gives every seeded user the password
'flat123' so you can log in and demo the app immediately, then imports
data/expenses_export.csv and prints the anomaly report to the console.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.database import SessionLocal, engine
from app.models import Base, User, ImportAnomaly
from app import auth as auth_module
from app import importer

CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "data", "expenses_export.csv")


def main():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()

    group = importer.seed_default_group(db)
    print(f"Seeded group '{group.name}' (id={group.id})")

    for u in db.query(User).all():
        u.password_hash = auth_module.hash_password("flat123")
    db.commit()
    print("Demo accounts ready (username / flat123): aisha, rohan, priya, meera, dev, sam")

    result = importer.import_csv(db, group.id, CSV_PATH, imported_by_user_id=1)
    print(f"\nImported {result['total_rows']} rows, {result['anomaly_count']} flagged. batch_id={result['batch_id']}")

    print("\n--- Import report ---")
    for a in db.query(ImportAnomaly).order_by(ImportAnomaly.row_number).all():
        if a.anomaly_types != "none":
            print(f"row {a.row_number:2d} [{a.resolution_status:16s}] {a.anomaly_types}")
            print(f"   {a.description}")

    pending = db.query(ImportAnomaly).filter(ImportAnomaly.resolution_status == "pending_approval").count()
    print(f"\n{pending} anomalies are waiting for approval in the 'Import & anomalies' tab of the app.")


if __name__ == "__main__":
    main()
