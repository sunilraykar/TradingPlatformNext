# Trading App UI Enhancement Requirements & Design Standard

**Version:** 1.1  
**Status:** Approved and mandatory for future UI work  
**Effective date:** 20 December 2026  
**Repository:** `sunilraykar/TradingPlatformNext`  
**Branch policy:** Commit directly to `main`; do not create branches, worktrees or pull requests.

This document is the authoritative reference for existing and future Trading App frontend screens, shared components, visual fixes and new UI work.

## 1. Purpose and scope

Deliver a professional institutional trading-terminal experience that is balanced, crisp, readable, consistent, precisely aligned and usable in both light and dark themes.

Included: typography, capitalization, themes, colour tokens, contrast, spacing, alignment, components, tables, charts, navigation, responsive layout, CSS architecture and visual QA.

Excluded unless separately approved: trading strategies, signals, calculations, indicators, order execution, broker connectivity, authentication, authorization, API contracts, backend services, database schemas and feature removal.

Preserve existing workflows, data meaning, permissions, APIs and feature availability. If a visual improvement appears to require a functional change, isolate it and obtain explicit approval first.

## 2. Approved design direction

| Dimension | Standard |
|---|---|
| Information density | Balanced: useful information without crowding or wasted space |
| Design direction | Institutional trading terminal: professional, restrained and data-focused |
| Primary accent | Professional blue |
| Typography | One consistent, crisp and readable UI font across every screen |
| Numerals | Tabular/monospaced numerals where they improve financial-data alignment |
| Capitalization | Title Case for navigation/section names; sentence case for explanatory text |
| Themes | Complete premium light and deep-navy dark themes |
| Alignment | Precise, repeatable alignment and component geometry |
| Content integrity | No clipped, skewed, stretched, blurred or unintentionally truncated text |

## 3. Typography

- Use one approved primary UI font family across the application. The implementation uses **Inter**.
- Use **DM Mono** only for numerical data where fixed-width digits improve scanability and column alignment.
- Standardize type roles: page titles, section headings, body, labels, table headers, values, controls and helper text.
- Standard body and control text should target 14 px or larger.
- Dense table content should target 13 px or larger; do not go below 12 px without a documented, tested exception.
- Use consistent weights. Avoid thin text for important content and excessive bolding.
- Use suitable line-height, normal letter spacing and font kerning. Disable synthetic font weights.
- Do not use text blur, text shadows, skew, scale, artificial letter spacing or opacity effects that make text look faded or distorted.
- Avoid broad global `!important` typography rules and arbitrary screen-specific font overrides.
- Typography must remain clear at supported browser zoom and desktop display scales.

## 4. Capitalization and language

- Use Title Case for concise navigation and section names where appropriate: “Option Chain”, “Active Trades”, “Market Intelligence”.
- Use sentence case for helper text, messages, descriptions and explanatory labels.
- Avoid unnecessary ALL-CAPS headings, labels, tabs and buttons.
- Preserve uppercase where it is a meaningful domain convention, ticker/instrument notation or abbreviation (for example NIFTY, NSE, LTP, OI, VWAP, PCR, ATM, ITM and OTM).
- Keep terminology consistent. Do not force capitalization with CSS `text-transform` when it makes labels harder to read.

## 5. Colour system

### Light theme

| Semantic purpose | Initial token |
|---|---|
| Page background | `#F3F6FA` |
| Card/panel surface | `#FFFFFF` |
| Primary text | `#17243A` |
| Secondary text | `#53647B` |
| Muted text | `#64748B` |
| Border | `#DCE3EC` |
| Primary blue | `#2563EB` |
| Hover surface | `#EAF0F8` |
| Positive | `#16834D` |
| Negative | `#C13D43` |

### Dark theme

| Semantic purpose | Initial token |
|---|---|
| Page background | `#101827` |
| Card/panel surface | `#172338` |
| Elevated surface | `#1D2A3D` |
| Primary text | `#F1F5FC` |
| Secondary text | `#B8C5D6` |
| Muted text | `#94A3B8` |
| Border | `#334155` |
| Primary blue | `#60A5FA` |
| Positive | `#4ADE80` |
| Negative | `#F87171` |

These values are starting tokens. The dark-theme blue uses a dark foreground (`#101827`) on blue-filled controls so the button label remains readable. Validate actual rendered foreground/background pairs and adjust any pair that fails contrast or readability.

### Semantic colour rules

- Blue is the primary interaction, selection, link and focus colour.
- Green and red primarily communicate positive and negative financial meaning or status.
- Neutral colours communicate structure and secondary information.
- Do not rely on colour alone to communicate a state; include text, iconography or another cue.
- Avoid excessive gradients, glow effects, saturated decorative backgrounds and unrelated accent colours.
- Light and dark themes share the same layout, typography, spacing and component geometry. Only theme tokens and theme-specific states change.

## 6. Contrast and accessibility

- Target WCAG 2.1 AA: at least 4.5:1 for normal text and 3:1 for large text.
- Meaningful UI boundaries, focus indicators and graphical controls should target at least 3:1 against adjacent colours.
- Test primary, secondary, muted, disabled, placeholder, selected, hover and focus states in both themes.
- Cards, panels, tables, tabs, inputs and dropdowns must be distinguishable from their surrounding surfaces.
- Disabled controls may be subdued, but labels must remain identifiable.
- All interactive controls need visible keyboard focus states and accessible names.
- Do not communicate trading state through colour alone.
- Respect reduced-motion preferences for non-essential animation.

## 7. Alignment, sizing and spacing

- Buttons in the same toolbar/action group share consistent height, padding, radius and baseline alignment.
- Text and icons are vertically centred and horizontally aligned within buttons, tabs, inputs and menu items.
- Inputs, dropdowns and related buttons share consistent dimensions.
- Align page titles, filters, actions, card edges and table boundaries to a predictable layout grid.
- Use a consistent spacing scale rather than arbitrary one-off margins and padding.
- Avoid layout shifts when data loads, tabs change, themes switch or status indicators update.
- Do not stretch, skew, rotate or scale text or controls to force a fit.
- Dialogs, popovers and menus must remain within the viewport and not be obscured.

Baseline geometry:
- Standard buttons: target 36–40 px height with adequate horizontal padding.
- Inputs/dropdowns: match standard button height within a control group.
- Icon buttons: consistent square hit area and optically centred icon.
- Cards/panels: consistent padding, border and radius.
- Dialogs: responsive maximum dimensions; internal content scrolls without clipping actions.

## 8. No clipping, truncation or distortion

Partially hidden labels, headings, table values, dropdown options, menu items, tooltips or dialog actions are defects. Text must not overlap icons, columns or borders. Important trading data must not be unintentionally truncated. Controls need usable hit areas.

Prevent page-level horizontal overflow where only a data table should scroll. For wide tables, use intentional table-level horizontal scrolling, sticky key columns where useful and persistent headers. Never compress text to illegibility.

## 9. Shared component standards

| Component | Mandatory standard |
|---|---|
| Primary button | Consistent blue style, clear label, adequate padding and hover/focus/disabled/loading states |
| Secondary button | Neutral surface/border; subordinate but clearly interactive |
| Destructive action | Explicit destructive styling and confirmation where existing action requires it |
| Tabs | Consistent geometry; active state obvious; inactive state readable; no clipped labels |
| Inputs | Visible boundary, readable value/placeholder, clear focus and error states |
| Dropdowns/menus | Readable options, adequate row height, correct layering and viewport-aware positioning |
| Tables | Consistent headers, numeric alignment, row spacing, sorting/filter states and overflow handling |
| Cards/panels | Shared surface, padding, radius, border and heading treatment |
| Badges/status | Consistent semantic mapping; readable text; not colour-only |
| Dialogs | Consistent title, body, footer actions, focus handling and viewport fit |
| Tooltips | Readable text, sufficient contrast, sensible delay and no clipping |
| Notifications | Consistent severity, iconography, hierarchy and dismissal behaviour |

## 10. Tables and financial data

- Right-align numeric values and align decimal places where appropriate.
- Use consistent decimal precision for the same data type and screen context.
- Keep headings distinct from values; avoid tiny uppercase headers.
- Format currency, percentages, quantities, timestamps and negative values consistently.
- Make LTP, entry, stop loss, target and P&L easy to scan.
- Use subtle row separators or restrained alternating surfaces; avoid excessive gridlines.
- Provide clear hover, selected, sorted and filtered row states.
- Use sticky headers for long tables where they improve usability.
- Preserve all information; do not hide or truncate important values to force a fit.
- Use green/red carefully and keep numeric values readable in both themes.

## 11. Navigation and information hierarchy

- Distinguish primary application navigation from screen-level tabs and local controls.
- Make the current location and selected tab unmistakable.
- Use consistent spacing, typography, active states and icon sizing.
- Avoid unnecessary horizontal scrolling in primary navigation.
- Group advanced settings logically rather than presenting an undifferentiated wall of tabs.
- Keep the global header stable and readable across screens and window sizes.

## 12. Charts and visualizations

- Use theme-aware chart surfaces, gridlines, axes, legends and tooltips.
- Ensure axis labels and legends remain readable at realistic screen sizes.
- Use consistent bullish/bearish and positive/negative semantic colours.
- Distinguish live and historical data clearly, including timestamps or freshness indicators.
- Do not allow chart labels, legends or controls to overlap or be clipped.
- Tooltips must use consistent numeric formatting and readable contrast.

## 13. Screen-specific coverage

| Screen/module | Enhancement focus |
|---|---|
| Application shell/header | Navigation hierarchy, active states, status indicators, theme toggle, user menu, alignment and responsiveness |
| AutoTrender | Market overview hierarchy, live/historical distinction, charts, signals, latest candle, calculated data and active trades |
| Market Intelligence | Consistent sub-navigation and layout across Option Chain, Swing Trades and Blast |
| Option Chain | Calls/Puts grouping, ATM emphasis, ITM/OTM context, numeric alignment, OI/volume/Greeks readability and restrained heatmap |
| Swing Trades | Consistent opportunity rows/cards, ranking, signal strength, price data and active-trade status |
| Blast | Clear signal hierarchy, status and supporting data; consistent components |
| Kite | Readable account overview, orders, positions, holdings, margins and P&L |
| Trade Terminal | Open/closed separation, entry/LTP/SL/target/P&L hierarchy, status, source/mode and action placement |
| Settings | Logical categories, consistent forms, labels, helper text, save/cancel states, warnings and advanced-setting grouping |
| Dialogs/overlays | Consistent sizing, typography, contrast, action alignment and viewport fit |

## 14. Responsive behaviour and zoom

- Support common desktop and laptop resolutions without clipping primary controls.
- Support narrower windows and tablet-sized layouts through deliberate reflow or controlled scrolling.
- Keep the application usable at common browser zoom levels; text must not distort or overlap.
- At smaller widths, prioritize essential controls and use intentional overflow for data-heavy tables.
- Do not solve responsive issues by reducing typography below the readability thresholds.

## 15. CSS and frontend implementation standards

- Create a central token layer for colours, typography, spacing, radii, borders, elevations and component dimensions.
- Use semantic tokens rather than scattering raw colours across components.
- Define complete light and dark token sets and apply them consistently.
- Consolidate duplicate/conflicting CSS; do not add another override layer to patch old overrides.
- Remove/refactor broad global selectors and `!important` rules that defeat component typography, theme or layout rules.
- Use shared components or shared styles for repeated controls and patterns.
- Avoid per-screen hard-coded colours and typography unless a documented semantic exception exists.
- Keep visual changes isolated from data flow and trading logic.
- Document any necessary exception.

## 16. Implementation phases

1. Audit and baseline: inventory screens, typography, colours, theme logic, duplicate CSS, layout defects and reusable components.
2. Design foundation: approve font/type scale; define semantic light/dark tokens, spacing, radii, borders and component geometry.
3. Shared components: standardize buttons, tabs, inputs, dropdowns, cards, tables, dialogs, badges, menus and notifications.
4. Priority screens: apply and validate on AutoTrender, Option Chain and Trade Terminal.
5. Remaining screens: migrate Swing Trades, Blast, Kite, Settings and application shell.
6. Responsive/accessibility: check viewport behaviour, keyboard focus, contrast, zoom and overflow.
7. Regression/release: run production build, functional smoke tests and visual acceptance checks before committing.

## 17. Acceptance criteria

A screen/component is complete only when applicable checks pass:

- [ ] The same approved primary font family and type scale are used consistently.
- [ ] Text is crisp and readable; no blur, skew, stretch, distortion or unintended text transformation.
- [ ] Capitalization follows Title Case/sentence case; unnecessary ALL-CAPS text is removed.
- [ ] Light mode has clean, bright surfaces and dark readable text.
- [ ] Dark mode has deep-navy surfaces and bright readable text.
- [ ] Foreground/background pairs meet contrast targets or have a documented exception.
- [ ] Buttons, icons, labels, inputs and tabs are correctly aligned and consistently sized.
- [ ] No important text, values, labels, controls, menu items or dialog actions are clipped or obscured.
- [ ] Tables preserve numeric alignment, precision and readable density.
- [ ] Selected, hover, focus, disabled, loading, error and semantic states are visually clear.
- [ ] No unintended page-level horizontal overflow; table overflow is deliberate and usable.
- [ ] The screen remains usable at supported desktop/laptop widths and common zoom levels.
- [ ] Switching themes does not change layout geometry or hide information.
- [ ] Existing behaviour, APIs, trading logic, permissions and feature availability are unchanged.
- [ ] The production build succeeds and relevant screen-level smoke tests pass.

## 18. Change governance

This document is the default reference for all future UI changes. New screens/components must adopt the shared tokens and component standards from the beginning. Future feature work must not silently reintroduce inconsistent fonts, colours, capitalization, spacing or component styling.

If a requested change conflicts with this standard, identify the conflict and obtain approval before deviating. Update this document when the design system intentionally changes and record the version/change summary. Version 1.1 records the contrast-validated dark-theme blue accent and its dark button foreground. This standard does not authorize changes to trading functionality or backend systems.

## 19. Repository and delivery constraints

- Target repository: `sunilraykar/TradingPlatformNext`.
- Make implementation changes directly on `main`.
- Do not create branches, worktrees or pull requests.
- Do not use the older `TradingPlatform` repository as the implementation target.
- Verify production build and regression-test affected screens before release.
- Preserve existing functionality; report any unavoidable behaviour change separately for approval.
