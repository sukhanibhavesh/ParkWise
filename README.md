# ParkWise

ParkWise helps mall visitors in Pune find their destination and, as the product grows, check parking availability and reserve a space before arrival.

## Current POC

The public home page lists six malls in Pune with their addresses and map directions. Each mall has a parking dashboard and a ParkSpot-style interactive 2D/3D map for browsing its levels and bays. The app has no login or registration flow; visitors can open the site directly.

The level dashboards show estimated capacities of 20 four-wheeler and 30 two-wheeler spaces per level, based on the earlier parking layout. Amanora Mall currently has sample availability data across its 100 planned spaces: 40 occupied, 20 booked, and 40 available. This is demonstration data, not live sensor availability, and reservations are not connected yet. Future phases include live occupancy, advance reservations with QR based payment, and occupancy updates from Adreno proximity sensor devices.

## Mall directory

- Phoenix Marketcity — G, B1, B2
- Amanora Mall — G, B1
- Phoenix Mall of the Millennium — B1, B2, B3
- The Pavillion — B1, B2
- Westend Mall — G, B1
- Seasons Mall — B1, B2

## Run locally

Requires Python 3.10 or newer.

```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
python wsgi.py
```

Open http://127.0.0.1:8000.

## Project notes

ParkWise began as a copy of ParkSpot. The existing parking facility, account, and administration modules remain in the codebase as legacy scaffolding, but they are not linked from the public ParkWise home page. The current version focuses on the Pune mall directory.
