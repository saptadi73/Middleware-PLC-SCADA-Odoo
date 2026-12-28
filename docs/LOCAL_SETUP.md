# Local Setup

## Backend

The local environment uses PostgreSQL database `scada_odoo_db` with role
`openpg`. The generated `.env` contains the local password and is intentionally
ignored by Git.

```powershell
cd C:\projek\Middleware-PLC-SCADA-Odoo
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```

PLC scheduler tasks are disabled until the new PLC address is supplied.

## Odoo 14 Business Category

The current Odoo workspace has these installed modules:

- `grt_mrp_business_category` `14.0.1.0.1`
- `grt_scada_business_category` `14.0.1.1.0`
- `grt_scada` `14.0.7.2.3`

The middleware defaults to `ODOO_SCADA_API_MODE=business_category` and reads
MOs through `/api/scada/bc/mo-list-detailed`. The Odoo service account must
have an active/default Business Category within its
`effective_business_category_ids`; the selected category must also match the
product, BoM, Manufacturing Team, and MO.

After the Odoo administrator supplies the category, set one of these in `.env`:

```dotenv
ODOO_BUSINESS_CATEGORY_ID=3
# or, if the ID is not yet known:
ODOO_BUSINESS_CATEGORY_NAME=Dairy
```

The BC endpoint rejects requests without a category when the user has multiple
or no effective categories. Odoo remains authoritative for access and
consistency validation.

## Frontend

The frontend project is `C:\projek\vue-middleware-scada` and its Vite proxy
already targets `http://localhost:8000`.

```powershell
cd C:\projek\vue-middleware-scada
npm install
npm run dev
```

Production build verification:

```powershell
npm run build
```
