/**
 * prompt-cache-pill — desktop half.
 *
 * Paints the portal status-bar prompt-cache pill:
 *   live    → warm amber (fire)
 *   cold    → ice cyan (deepened in light themes)
 *   unknown → "Cache Unknown" in the shell's tertiary ink. No route clock
 *             applies (a local server, or an undeclared loopback route whose
 *             expiry is not declared) — core renders it as a bare "Cache";
 *             the observer below renames it. The clock produces identical
 *             windows for a local server and an undeclared router, so the
 *             pill never claims "local": that would lie for one of them.
 *
 * The portal shell pins every chip to primary ink, hiding the state colour,
 * so this injects scoped exceptions. The gateway half (../__init__.py) makes
 * the pill appear at all for loopback routes fronting a hosted API.
 *
 * Plain ESM, loaded uncompiled by the desktop app. No imports needed: the
 * style is appended to <head> on register and removed on unload.
 */

const STYLE_ID = 'prompt-cache-pill'

const CSS = `
:root[data-shell='portal'] [data-slot='portal-status-bar-chip'][data-status-item='prompt-cache'] > .text-ds-success {
  color: var(--portal-status-attention, #f2c230);
}
:root[data-shell='portal'] [data-slot='portal-status-bar-chip'][data-status-item='prompt-cache'] > .text-ds-warning {
  color: var(--portal-raw-cyan, #00f2f2);
}
:root[data-shell='portal']:not(.dark) [data-slot='portal-status-bar-chip'][data-status-item='prompt-cache'] > .text-ds-warning {
  color: var(--portal-raw-cyan-ink-light, #00696b);
}
`

const UNKNOWN_LABEL = 'Cache Unknown'

function paintChip(chip) {
  const face = chip.firstElementChild

  if (!face) {
    return
  }

  const label = face.querySelector('.truncate')
  const live = face.classList.contains('text-ds-success')
  const cold = face.classList.contains('text-ds-warning')

  if (live || cold) {
    // Normalize the live/cold label: pipe divider, capitalized state word.
    if (label) {
      const next = label.textContent
        .replace(/\s*·\s*/, ' | ')
        .replace(/\blive\b/, 'Live')
        .replace(/\bcold\b/, 'Cold')

      if (next !== label.textContent) {
        label.textContent = next
      }
    }

    return
  }

  // Unknown state: no live/cold class. Rename the bare "Cache" label; the
  // tertiary ink already reads as "no information".
  if (label && label.textContent !== UNKNOWN_LABEL) {
    label.textContent = UNKNOWN_LABEL
  }
}

function paintAll() {
  document
    .querySelectorAll("[data-slot='portal-status-bar-chip'][data-status-item='prompt-cache']")
    .forEach(paintChip)
}

export default {
  id: STYLE_ID,
  name: 'Prompt cache pill',
  description: 'Fire/ice ink for the prompt-cache status pill (amber live, cyan cold, unknown otherwise).',
  register(ctx) {
    let style = document.querySelector(`style[data-plugin="${STYLE_ID}"]`)

    if (!style) {
      style = document.createElement('style')
      style.setAttribute('data-plugin', STYLE_ID)
      document.head.appendChild(style)
    }

    style.textContent = CSS

    // The pill re-renders on every tick; repaint after each mutation batch.
    let scheduled = false
    const observer = new MutationObserver(() => {
      if (scheduled) {
        return
      }

      scheduled = true
      requestAnimationFrame(() => {
        scheduled = false
        paintAll()
      })
    })

    observer.observe(document.body, { childList: true, characterData: true, subtree: true })
    paintAll()

    ctx.onDispose(() => {
      observer.disconnect()
      style.remove()
    })
  },
}
