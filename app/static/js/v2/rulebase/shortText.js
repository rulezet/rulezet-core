/**
 * shortText.js — a long description (MISP galaxies: markdown, links, several paragraphs) as one short plain line for a
 * list: markdown and links taken off, spaces collapsed, cut at a word before `max` characters. The full text stays in
 * the details / the tooltip.
 */
export function shortText(text, max = 120) {
    let t = String(text || '')
        .replace(/!\[[^\]]*\]\([^)]*\)/g, '')                 // images
        .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')              // [text](link) → text
        .replace(/https?:\/\/\S+/g, '')                        // bare links
        .replace(/[`*_>#~|]+/g, ' ')                           // markdown marks
        .replace(/\s+/g, ' ').trim()
    if (t.length <= max) return t
    t = t.slice(0, max)
    const cut = t.lastIndexOf(' ')
    return (cut > max * 0.6 ? t.slice(0, cut) : t).replace(/[\s,.;:(-]+$/, '') + '…'
}
