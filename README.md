# CIPHER — Incident Response Dashboard

CIPHER is a dark, premium incident-response command center for security teams. The UI is designed around fast triage: critical incidents, response time, action items, AI readiness, and Workmind Copilot recommendations are visible in one focused workspace.

![CIPHER dashboard motion preview](docs/cipher-motion.svg)

## UI highlights

- Full-viewport CIPHER dashboard with no IDE, developer sidebar, or code-chat chrome.
- Crimson incident states with restrained red lighting and metallic geometric background planes.
- Glassmorphism metric cards for active incidents, mean time to respond, open actions, and AI readiness.
- Incident command queue with severity, ownership, status, and incident detail drawer.
- Workmind Copilot response briefing with memory-backed evidence and suggested next actions.
- Global search palette with keyboard shortcut support (`⌘K` / `Ctrl+K`).
- Responsive layout for desktop, tablet, and narrow screens.
- Bottom Workmind command bar for incident analysis prompts.

## Motion and interaction design

The dashboard uses motion to communicate operational state without distracting from incident data:

| Interaction | Motion behavior |
| --- | --- |
| Active incident | Crimson edge glow and selected-row highlight |
| Positive operational signal | Green status indicator and readiness ring |
| Incident selection | Detail drawer slides in from the right |
| Global search | Palette fades and lifts into view; `Esc` closes it |
| Command submission | Toast confirms that Workmind is analyzing the request |
| Hover states | Borders brighten and controls lift subtly |
| Background | Slow-looking geometric lighting is created with layered, restrained gradients |

The animated preview above is a lightweight SVG asset intended for repository documentation. The production dashboard motion is implemented in CSS and JavaScript so it remains dependency-free.

## Project structure

```text
.
├── index.html             # Dashboard markup and accessible interaction targets
├── styles.css             # Base layout and component styles
├── reference-theme.css    # CIPHER dark theme and dashboard visual system
├── reference-final.css    # Reference-specific transparency, background, and command bar layer
├── drawer.css             # Incident detail drawer styles
├── command.css            # Global search palette styles
├── app.js                 # Navigation, filters, drawer, search, and command interactions
└── docs/
    └── cipher-motion.svg  # Animated README preview
```

## Run locally

This is a dependency-free static frontend. Open [`index.html`](./index.html) directly in a browser, or serve the folder with any static server:

```bash
python3 -m http.server 8080
```

Then visit <http://localhost:8080>.

## Test the UI

1. Click an incident row to open the detail drawer.
2. Use **All**, **Critical**, and **Assigned to me** to filter the queue.
3. Click **Search anything** or press `⌘K` / `Ctrl+K` to open global search.
4. Use a Copilot suggested action and confirm the toast feedback.
5. Enter a prompt in the bottom command bar and press `Enter` or **Send**.
6. Resize the browser to verify the responsive sidebar and command bar.

## Design direction

The visual language combines Apple-like clarity with Linear-inspired density: black and charcoal surfaces, metallic silver geometry, white typography, crimson critical states, and green-only positive operational signals. Transparency is controlled so text and action targets remain readable against the background lighting.

## Branch

The implementation is maintained on the [`UI/UX`](https://github.com/mohdirhaam0007-eng/CIPHER/tree/UI/UX) branch.
