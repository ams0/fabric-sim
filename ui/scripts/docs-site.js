// Filter the page list by title, and fold it away on small screens.
const toc = document.querySelector('.toc details')
if (matchMedia('(max-width: 50rem)').matches) toc.open = false
toc.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' })
toc.querySelector('input').addEventListener('input', (event) => {
  const query = event.target.value.trim().toLowerCase()
  for (const section of toc.querySelectorAll('section')) {
    const items = [...section.querySelectorAll('li')]
    for (const item of items) item.hidden = !item.textContent.toLowerCase().includes(query)
    section.hidden = items.every((item) => item.hidden)
  }
})
