// The Wallet page's pieces that have to come from Crossmint and Stytch: signing in, the card
// form, and the bank's check on a payment approval. The console page calls
// window.StewardWallet; everything else on the page is plain JavaScript.
//
// Card numbers and security codes are typed into Crossmint's own frames, never into the page.
// The session's JWT goes from here to the console server (on this machine), which calls
// Crossmint with it.
import { createRef } from "react";
import { createRoot } from "react-dom/client";
import { createStytchClient } from "@stytch/vanilla-js/headless";
import {
  CrossmintCvcRecollection,
  CrossmintPaymentMethodManagement,
  CrossmintProvider,
  OrderIntentVerification,
} from "@crossmint/client-sdk-react-ui";

// 30 days. Must not exceed the Stytch Dashboard → Frontend SDK → max session duration
// (set that to at least 43200 minutes in Test and Live). The JWT itself lasts minutes;
// Stytch's session_token in the browser is what survives reloads for this long.
const SESSION_MINUTES = 30 * 24 * 60;
// A module constant: the card form reloads its frame when this array changes.
const MODES = ["new", "existing"];

let stytch = null;
let apiKey = "";

function init(config) {
  if (!stytch) stytch = createStytchClient(config.stytchToken);
  apiKey = config.crossmintKey;
}

// The signed-in session, or null: { jwt, email }.
function session() {
  if (!stytch || !stytch.session.getSync()) return null;
  const tokens = stytch.session.getTokens();
  const user = stytch.user.getSync();
  const email = (user && user.emails && user.emails[0] && user.emails[0].email) || "";
  return tokens && tokens.session_jwt ? { jwt: tokens.session_jwt, email } : null;
}

// Right after the page loads, Stytch may still be reading the saved session.
function sessionLoaded(ms) {
  return new Promise((resolve) => {
    if (stytch.session.getSync()) return resolve(true);
    let stop = () => {};
    const timer = setTimeout(() => {
      stop();
      resolve(!!stytch.session.getSync());
    }, ms);
    stop = stytch.session.onChange((s) => {
      if (!s) return;
      clearTimeout(timer);
      stop();
      resolve(true);
    });
  });
}

// Extend the session and get a fresh JWT (it lasts minutes). Null once the session is over.
async function refresh() {
  if (!stytch || !(await sessionLoaded(1500))) return null;
  try {
    await stytch.session.authenticate({ session_duration_minutes: SESSION_MINUTES });
  } catch {
    // A network blip keeps the session; Stytch clears it itself when it has really ended.
  }
  return session();
}

async function sendCode(email) {
  const res = await stytch.otps.email.loginOrCreate(email, { expiration_minutes: 10 });
  return res.method_id;
}

async function verifyCode(methodId, code) {
  await stytch.otps.authenticate(code, methodId, { session_duration_minutes: SESSION_MINUTES });
  return session();
}

async function signOut() {
  try {
    await stytch.session.revoke();
  } catch {
    // already over
  }
}

function mount(el, node) {
  const root = createRoot(el);
  root.render(<CrossmintProvider apiKey={apiKey}>{node}</CrossmintProvider>);
  return () => root.unmount();
}

const titleCase = (s) => String(s || "card").replace(/(^|[\s_-])\w/g, (c) => c.toUpperCase());
const label = (pm) =>
  pm && pm.type === "card" && pm.card
    ? `${titleCase(pm.card.brand)} ending ${pm.card.last4}`
    : "Saved payment method";

// Crossmint's card form: the user's saved cards to pick from, and a form to add one. It has no
// button of its own; the page's button calls submit().
function cardForm(el, { jwt, onSelected, onReady, onChange }) {
  const ref = createRef();
  const unmount = mount(
    el,
    <CrossmintPaymentMethodManagement
      ref={ref}
      jwt={jwt}
      allowedModes={MODES}
      onReady={onReady}
      onChange={onChange}
      onPaymentMethodSelected={(pm) => onSelected({ id: pm.paymentMethodId, label: label(pm) })}
    />,
  );
  return {
    submit: () =>
      ref.current
        ? ref.current.submit()
        : Promise.resolve({ status: "unavailable", message: "The card form is still loading." }),
    unmount,
  };
}

const asError = (e, fallback) =>
  e instanceof Error ? e : new Error((e && e.message) || fallback);

// Mount a component into its own child of `el`, and say when it's done. close() unmounts it and
// removes its frame; it's safe to call more than once.
function step(el, render) {
  const host = document.createElement("div");
  el.append(host);
  let unmount = () => {};
  const done = new Promise((resolve, reject) => {
    unmount = mount(host, render(resolve, reject));
  });
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    setTimeout(() => {
      unmount();
      host.remove();
    }, 0);
  };
  done.then(close, close);
  return { done, close };
}

// The card network's check on a payment approval: the bank's own steps, then done.
function verify(el, orderIntent) {
  return step(el, (resolve, reject) => (
    <OrderIntentVerification
      orderIntent={orderIntent}
      displayName="Steward"
      onVerificationComplete={() => resolve()}
      onVerificationError={(e) => reject(asError(e, "The bank's check didn't finish."))}
    />
  ));
}

// The card's security code again, in Crossmint's frame, when the approval asks for it.
function cvc(el, { jwt, paymentMethodId }) {
  return step(el, (resolve, reject) => (
    <CrossmintCvcRecollection
      jwt={jwt}
      paymentMethodId={paymentMethodId}
      onComplete={() => resolve()}
      onError={(e) => reject(asError(e, "The security code wasn't saved."))}
    />
  ));
}

window.StewardWallet = { init, session, refresh, sendCode, verifyCode, signOut, cardForm, verify, cvc };
