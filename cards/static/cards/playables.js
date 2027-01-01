/* eslint-env browser */
// Filtering, sorting and paging for the static site (see `manage.py export_site`).
// Every tile is already in the page; this mirrors the query logic in
// cards/views.py and uses the same URL parameters.
(() => {
  const PAGE_SIZE = 100
  const form = document.getElementById('filters')
  const list = document.querySelector('.tiles')
  if (!list) return // nothing listed yet
  const count = document.querySelector('.count')
  const threshold = Number(form.dataset.threshold)

  const tiles = [...list.children].map((el) => ({
    el,
    set: el.dataset.set,
    rarity: el.dataset.rarity,
    finish: el.dataset.finish,
    colors: el.dataset.colors.split('/'),
    pattern: 'pattern' in el.dataset,
    price: Number(el.dataset.price),
    number: el.dataset.number,
    name: el.dataset.name,
    search: el.dataset.name.toLowerCase(),
    published: el.dataset.published
  }))

  const asc = (key) => (a, b) => (a[key] < b[key] ? -1 : a[key] > b[key] ? 1 : 0)
  const desc = (key) => (a, b) => asc(key)(b, a)
  const SORTS = {
    price: [desc('price'), asc('number')],
    price_asc: [asc('price'), asc('number')],
    number: [asc('number'), desc('price')],
    name: [asc('name'), desc('price')],
    newest: [desc('published'), asc('number')]
  }

  const pager = document.createElement('nav')
  pager.className = 'pager'
  pager.setAttribute('aria-label', 'Pages')
  list.after(pager)

  const empty = document.createElement('p')
  empty.className = 'empty'
  empty.textContent = 'No cards match these filters.'
  list.after(empty)

  function pageLink (params, page, text) {
    const target = new URLSearchParams(params)
    target.set('page', page)
    const link = document.createElement('a')
    link.href = `?${target}`
    link.textContent = text
    return link
  }

  function fillForm (params) {
    for (const name of ['set', 'finish', 'color', 'pattern', 'min', 'q']) {
      if (form.elements[name]) form.elements[name].value = params.get(name) ?? ''
    }
    form.elements.sort.value = Object.hasOwn(SORTS, params.get('sort')) ? params.get('sort') : 'price'
    const rarities = params.getAll('rarity')
    for (const box of form.querySelectorAll('input[name=rarity]')) box.checked = rarities.includes(box.value)
  }

  function render () {
    const params = new URLSearchParams(location.search)
    const sets = params.getAll('set').filter(Boolean)
    const rarities = params.getAll('rarity').filter(Boolean)
    const finish = params.get('finish')
    const color = params.get('color')
    const pattern = params.get('pattern')
    const rawQuery = (params.get('q') ?? '').trim()
    const query = rawQuery.toLowerCase()
    const rawMin = (params.get('min') ?? '').trim()
    const requested = Number(rawMin)
    const min = rawMin && Number.isFinite(requested) && requested >= threshold ? requested : null
    const sort = Object.hasOwn(SORTS, params.get('sort')) ? params.get('sort') : 'price'

    const matches = tiles.filter(
      (t) =>
        (!sets.length || sets.includes(t.set)) &&
        (!rarities.length || rarities.includes(t.rarity)) &&
        (!finish || t.finish === finish) &&
        (!color || t.colors.includes(color)) &&
        (pattern !== 'none' || !t.pattern) &&
        (pattern !== 'only' || t.pattern) &&
        (min === null || t.price >= min) &&
        (!query || t.search.includes(query) || t.number.toLowerCase() === query)
    )
    const [first, second] = SORTS[sort]
    matches.sort((a, b) => first(a, b) || second(a, b))

    const pages = Math.max(1, Math.ceil(matches.length / PAGE_SIZE))
    const page = Math.min(Math.max(1, Number.parseInt(params.get('page'), 10) || 1), pages)
    list.replaceChildren(...matches.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE).map((t) => t.el))

    const plural = matches.length === 1 ? '' : 's'
    const floor = (min ?? threshold).toFixed(2)
    count.textContent = `${matches.length.toLocaleString('en-US')} printing${plural} at $${floor} or more`
    empty.hidden = matches.length > 0

    const items = []
    if (page > 1) items.push(pageLink(params, page - 1, '\u2190 Previous'))
    const label = document.createElement('span')
    label.textContent = `Page ${page} of ${pages}`
    items.push(label)
    if (page < pages) items.push(pageLink(params, page + 1, 'Next \u2192'))
    pager.replaceChildren(...items)
    pager.style.display = pages > 1 ? '' : 'none'
  }

  function show (search) {
    history.pushState(null, '', search ? `?${search}` : location.pathname)
    render()
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault()
    const params = new URLSearchParams(new FormData(form))
    for (const [key, value] of [...params]) if (!value) params.delete(key, value)
    show(params.toString())
  })

  pager.addEventListener('click', (event) => {
    const link = event.target.closest('a')
    if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    show(new URL(link.href).searchParams.toString())
    window.scrollTo(0, 0)
  })

  window.addEventListener('popstate', () => {
    fillForm(new URLSearchParams(location.search))
    render()
  })

  fillForm(new URLSearchParams(location.search))
  render()
})()
