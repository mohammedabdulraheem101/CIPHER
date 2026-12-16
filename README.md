# CIPHER — Incident Response Agent

CIPHER is a dark, operational incident-response workspace for retaining context, investigating incidents, coordinating response, and turning organizational knowledge into action. This `UI/UX` branch contains the responsive dashboard prototype and interaction model.

![CIPHER dashboard motion preview](docs/cipher-dashboard-motion.svg)

> Premium Apple + Linear-inspired dark glass UI with metallic CIPHER branding, charcoal surfaces, restrained crimson alert lighting, and readable operational data.

## Implemented dashboard experience

- Full-viewport CIPHER dashboard with no IDE, VS Code, Chat, Claude Code, or developer-tool chrome.
- CIPHER branding, workspace selector, command-center navigation, intelligence navigation, security status, and profile controls.
- Breadcrumb header, global search command palette (`⌘ K` / `Ctrl K`), notification indicator, help affordance, and profile area.
- Live operations welcome state with **Declare incident** action.
- Active Incidents, Mean Time to Respond, Open Action Items, and AI Readiness Score metric cards.
- Incident command queue with severity, status, service, age, ownership, filtering, and incident detail drawer.
- Workmind Copilot response briefing with evidence/memory count, suggested next actions, and prompt input.
- Bottom command bar for incident analysis, model selection, attachment affordance, and send feedback.
- Responsive sidebar, metric grid, dashboard columns, command bar, drawers, and search palette.

![Incident response workflow](docs/incident-response-flow.svg)

## Complete Workmind feature map

The requested 92 capabilities are grouped below by product surface. The current UI demonstrates the incident-command shell and provides the visual foundation for progressively connecting the remaining modules.

### Persistent Memory — 1–14

1. Long-term memory; 2. Employee preference learning; 3. Decision history; 4. Relationship memory; 5. Temporal memory; 6. Contradiction detection; 7. Memory evolution; 8. Memory source tracking; 9. Memory correction; 10. Memory deletion; 11. Memory confidence scoring; 12. Memory freshness and decay; 13. Mental models; 14. Knowledge graph.

### AI Work Assistant — 15–24

15. Context-aware AI chat; 16. Project-specific assistance; 17. Historical question answering; 18. Email drafting; 19. Document analysis; 20. Task extraction; 21. Deadline reminders; 22. Follow-up generation; 23. Project status summaries; 24. Context-aware recommendations.

### Meeting Intelligence — 25–32

25. Meeting transcription; 26. Meeting summaries; 27. Decision extraction; 28. Action-item extraction; 29. Responsibility assignment; 30. Deadline identification; 31. Unresolved question detection; 32. Meeting history comparison.

### Project Intelligence — 33–41

33. Multiple project workspaces; 34. Project timelines; 35. Task tracking; 36. Dependency tracking; 37. Decision tracking; 38. Risk identification; 39. Project health monitoring; 40. Historical project comparisons; 41. Recurring blocker detection.

### Employee Knowledge Management — 42–49

42. Employee knowledge profiles; 43. Knowledge transfer; 44. Project handover reports; 45. Employee onboarding assistant; 46. Technical documentation; 47. Client interaction history; 48. Searchable organizational knowledge; 49. Previous problem and solution tracking.

### Proactive Intelligence — 50–57

50. Unresolved task detection; 51. Conflicting deadline alerts; 52. Outdated information detection; 53. Missing decision ownership alerts; 54. Repeated mistake detection; 55. Knowledge gap detection; 56. Weekly intelligence reports; 57. Proactive recommendations.

### Security & Privacy — 58–66

58. Role-based access control; 59. Private employee memories; 60. Shared project memories; 61. Encryption; 62. Audit logs; 63. Permission-controlled retrieval; 64. Sensitive information redaction; 65. Prompt injection protection; 66. User-controlled data deletion.

### Integrations — 67–74

67. Slack integration; 68. Microsoft Teams integration; 69. Gmail integration; 70. Google Calendar integration; 71. Google Drive integration; 72. Document uploads; 73. Audio and transcript uploads; 74. Voice-based assistant.

### Dashboard & Analytics — 75–84

75. Memory dashboard; 76. Memory timeline; 77. Interactive knowledge graph; 78. Memory search; 79. Employee intelligence dashboard; 80. Project analytics; 81. Memory evolution history; 82. Source and evidence viewer; 83. AI memory benchmark; 84. Before/after memory comparison.

### Hindsight Core — 85–92

85. Retain; 86. Recall; 87. Reflect; 88. Memory consolidation; 89. Observations; 90. Mental models; 91. Temporal and semantic retrieval; 92. Graph-based retrieval.

## Interaction guide

| Surface | Interaction | Result |
| --- | --- | --- |
| Left navigation | Select a module | Active state changes and a feedback toast confirms the selected view |
| Incident queue | Select a row | Opens the incident detail drawer with assessment, owners, and recommended actions |
| Queue filters | Select All, Critical, or Assigned to me | Filters incidents without leaving the dashboard |
| Global search | Click Search anything or press `⌘ K` / `Ctrl K` | Opens the searchable command palette |
| Copilot input | Enter a question and press Enter or select send | Shows the Workmind analysis feedback state |
| Command bar | Enter a response request and select Send | Shows analysis feedback while preserving dashboard context |
| Declare incident | Select the primary action | Opens the declaration feedback state |
| Drawer actions | Resolve, escalate, or create a recommended task | Updates the response feedback state |

## Visual system

- **Palette:** near-black canvas, charcoal glass panels, metallic silver logo, white operational text, crimson critical state, green positive state.
- **Surfaces:** translucent gradients, thin borders, controlled blur, restrained inner highlights, and readable contrast.
- **Lighting:** diagonal geometric planes and red edge lighting stay behind text and controls.
- **Typography:** existing Manrope and DM Mono pairing is preserved.
- **Responsive behavior:** navigation, metric cards, dashboard columns, and command bar adapt at tablet and mobile widths.

## Run locally

No build tool or package installation is required. Open [`index.html`](index.html) directly, or run `python3 -m http.server 8000` and open `http://localhost:8000`.

## Test checklist

- Test module navigation and active states.
- Open an incident row and test drawer, close, resolve, escalate, and recommended actions.
- Open global search with the button and keyboard shortcut.
- Test All, Critical, and Assigned to me filters.
- Submit Copilot and bottom command-bar prompts.
- Resize through desktop, tablet, and mobile widths.
- Confirm no developer tooling or IDE-like side panel is present.

## Main files

- [`index.html`](index.html) — accessible dashboard structure and controls.
- [`app.js`](app.js) — navigation, filtering, drawer, search, and command interactions.
- [`styles.css`](styles.css) — base layout and component styles.
- [`reference-theme.css`](reference-theme.css) — CIPHER dark visual system.
- [`reference-final.css`](reference-final.css) — reference refinement, transparency, geometric background, and command bar.
- [`drawer.css`](drawer.css) — incident details drawer.
- [`command.css`](command.css) — global search command palette.
- [`docs/`](docs/) — README motion visuals.

## Roadmap

The recommended first product increment is the incident-response core: persistent memory, context-aware Copilot, meeting extraction, project health, employee handover, proactive intelligence, and security/privacy controls. Integrations, advanced analytics, voice, benchmarks, and the complete Hindsight Core can then connect progressively without changing the dashboard shell.
