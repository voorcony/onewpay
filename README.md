# onewpay - Checkout Page Generation System

Multi-tenant checkout link generator with Shopify integration.  
Generates checkout pages with exact price matching via tiered product variants ($1/$5/$10/$20/$50/$100).

## Architecture

```
dashborad.onewpay.com          checkout.onewpay.com
      │                              │
  FastAPI (8110)                FastAPI (8111)
      │                              │
      └──────── SQLite DB ───────────┘
                    │
               Shopify Storefront API → Shopify Checkout
```

## Components

### Dashboard (`dashboard/`)
- FastAPI backend with JWT auth + RBAC (super_admin / admin / staff)
- Alpine.js SPA frontend (single file)
- User management, Shopify config CRUD, order management

### Checkout (`checkout/`)
- Public-facing checkout pages
- Displays product info + pay button → redirects to Shopify

## Price Matching

Uses multi-tier variant matching on the Adjustable Pillow product:
- Tier prices: $1, $5, $10, $20, $50, $100
- Any target price broken down into optimal tier combination
- No discount codes needed — exact price via multiple line items

## Setup

1. Copy `.env.example` to `.env` and fill in credentials
2. Install: `pip install -r requirements.txt`
3. Run dashboard: `uvicorn dashboard.main:app --port 8110`
4. Run checkout: `uvicorn checkout.main:app --port 8111`

## Nginx

See nginx configs in deploy.sh for `dashborad.onewpay.com` + `checkout.onewpay.com`.
