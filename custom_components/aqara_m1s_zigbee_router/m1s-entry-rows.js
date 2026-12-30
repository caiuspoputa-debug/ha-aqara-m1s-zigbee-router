// Only the M1S integration detail page. Keep HA's native rows and actions.
const domain = "aqara_m1s_zigbee_router";
const route = "/config/integrations/integration/" + domain;
const pageTag = "ha-config-integration-page";
const shells = [
  "home-assistant", "home-assistant-main", "partial-panel-resolver",
  "ha-panel-config", "ha-config-integrations",
].join(",");

// Resolve theme variables on the parent, before overriding the row's color.
// The native entry wrapper and its expanded device list share this variable.
const css = `
  @media not (forced-colors: active) {
    :host {
      --m1s-alternate-surface: color-mix(in srgb,
        var(--card-background-color, white) 92%, var(--primary-text-color, #222));
    }
    ha-config-entry-row:nth-of-type(even):not(.attention) {
      --card-background-color: var(--m1s-alternate-surface);
    }
  }
`;

function findPage(root) {
  const page = root.querySelector(pageTag);
  if (page?.shadowRoot) return page;
  for (const shell of root.querySelectorAll(shells)) {
    if (!shell.shadowRoot) continue;
    const child = findPage(shell.shadowRoot);
    if (child) return child;
  }
}

let style;
let timer;
function update(attempt = 0) {
  clearTimeout(timer);
  if (!location.pathname.replace(/\/+$/, "").endsWith(route)) {
    style?.remove();
    style = undefined;
    return;
  }
  const root = findPage(document)?.shadowRoot;
  const row = root?.querySelector("ha-config-entry-row");
  if (!row || row.data?.entry?.domain !== domain) {
    // Lazy-loaded panels may appear after navigation. Never poll indefinitely.
    if (attempt < 20) {
      timer = setTimeout(() => update(attempt + 1), Math.min(50 * 2 ** attempt, 1000));
    }
    return;
  }
  if (style?.parentNode === root) return;
  style?.remove();
  style = document.createElement("style");
  style.textContent = css;
  root.append(style);
}

// Handle in-app navigation, direct URLs, and the browser's Back/Forward buttons.
function navigate() { update(); }
window.addEventListener("location-changed", navigate);
window.addEventListener("popstate", navigate);
window.addEventListener("pageshow", navigate);
window.navigation?.addEventListener("currententrychange", navigate);
update();
