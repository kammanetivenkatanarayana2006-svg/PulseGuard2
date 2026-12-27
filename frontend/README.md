# PulseGuard Frontend

React + Vite + Tailwind CSS + Recharts + Axios + React Router implementation of the approved PulseGuard MVP screens.

## Setup

```bash
npm install
copy .env.example .env
npm run dev
```

`VITE_API_BASE_URL` points at the FastAPI backend (default example: `http://127.0.0.1:8000`).

## Scripts

- `npm run dev` – local development server
- `npm run build` – production build
- `npm run preview` – preview the production build
- `npm run lint` – ESLint
- `npm test` – Vitest unit tests

## Session storage decision

No HttpOnly-cookie session endpoint exists in the approved backend contract. The MVP stores the bearer access token in `sessionStorage`, which clears when the tab/session ends and is attached by the central Axios client. This is **not equivalent to an HttpOnly cookie**: JavaScript can read it, so XSS could steal it. The trade-off is accepted for the MVP and should be revisited if a cookie-based session contract is approved.

## Backend compatibility

API paths and fields follow `docs/API_CONTRACT.md`. Unsupported backend capabilities (admin APIs, profile editing, public-visibility updates, notification detail/provider test endpoints) are not fabricated in the UI.
