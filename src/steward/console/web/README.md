# Wallet components

`wallet.jsx` is the part of the console's Wallet page that has to come from Crossmint and Stytch:
signing in (Stytch email codes), Crossmint's card form, and the bank's check on a payment
approval. It's built into `../static/wallet.js`, which is committed, so running the console
needs no Node. Sign-in asks Stytch for a 30-day session (`SESSION_MINUTES`); the Stytch
Dashboard Frontend SDK max session duration must be at least 43200 minutes or the request is
capped/rejected.

To change it: `npm install && npm run build` here, then commit `../static/wallet.js` with it.
Versions are pinned in `package.json` and `package-lock.json`.
