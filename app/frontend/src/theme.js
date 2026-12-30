const STORAGE_KEY = 'cic-theme'
const DARK_CLASS = 'dark'

export function readTheme() {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

export function applyTheme(theme) {
  document.documentElement.classList.toggle(DARK_CLASS, theme === 'dark')
}

export function saveTheme(theme) {
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    // Stockage refusé : le thème reste valable pour la page ouverte.
  }
}
