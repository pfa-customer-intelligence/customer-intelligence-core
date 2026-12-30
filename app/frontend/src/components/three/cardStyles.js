// Apparence d'une carte par source : dégradé, encre, contour SIM et anneau décoratif.
export const CARD_STYLES = {
  telco: { label: 'Télécom', name: 'télécom', gradient: ['#8B5CF6', '#7C3AED', '#5B21B6'], ink: '#FFFFFF', sim: true },
  kkbox: { label: 'Abonnements', name: 'abonnements', gradient: ['#9333EA', '#7627B9', '#581C87'], ink: '#FFFFFF' },
  amex: { label: 'Carte de crédit', name: 'carte de crédit', gradient: ['#D6CCFF', '#B5A2FA', '#9A80F2'], ink: '#1E1B4B' },
  bank: { label: 'Banque', name: 'banque', gradient: ['#4F46E5', '#3730A3', '#1E1B4B'], ink: '#FFFFFF', ring: true },
}

export const ACCENT = '#FFC21A'

export function cardGradient(source) {
  return `linear-gradient(135deg, ${CARD_STYLES[source].gradient.join(', ')})`
}
