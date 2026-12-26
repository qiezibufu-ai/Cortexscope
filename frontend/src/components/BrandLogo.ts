export function brandLogo(size: number, idPrefix: string): string {
  const bg = `${idPrefix}-bg`
  const core = `${idPrefix}-core`
  const wave = `${idPrefix}-wave`
  const halo = `${idPrefix}-halo`
  const clip = `${idPrefix}-clip`
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="${size}" height="${size}" aria-hidden="true">
    <defs>
      <linearGradient id="${bg}" x1="16" y1="16" x2="240" y2="240" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#3574f0"/>
        <stop offset="52%" stop-color="#14b8d4"/>
        <stop offset="100%" stop-color="#6c5ce7"/>
      </linearGradient>
      <linearGradient id="${core}" x1="44" y1="44" x2="212" y2="212" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#1f232c"/>
        <stop offset="100%" stop-color="#111318"/>
      </linearGradient>
      <linearGradient id="${wave}" x1="60" y1="120" x2="196" y2="112" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#38e8ff"/>
        <stop offset="55%" stop-color="#e8fbff"/>
        <stop offset="100%" stop-color="#67e8f9"/>
      </linearGradient>
      <radialGradient id="${halo}" cx="50%" cy="50%" r="50%">
        <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.7"/>
        <stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>
      </radialGradient>
      <clipPath id="${clip}">
        <rect x="44" y="44" width="168" height="168" rx="32"/>
      </clipPath>
    </defs>
    <rect x="12" y="12" width="232" height="232" rx="54" fill="url(#${bg})"/>
    <rect x="13.5" y="13.5" width="229" height="229" rx="52.5" fill="none" stroke="#ffffff" stroke-opacity="0.28" stroke-width="3"/>
    <g fill="#ffffff" fill-opacity="0.28">
      <rect x="86" y="25" width="12" height="19" rx="5"/>
      <rect x="122" y="25" width="12" height="19" rx="5"/>
      <rect x="158" y="25" width="12" height="19" rx="5"/>
      <rect x="86" y="212" width="12" height="19" rx="5"/>
      <rect x="122" y="212" width="12" height="19" rx="5"/>
      <rect x="158" y="212" width="12" height="19" rx="5"/>
      <rect x="25" y="86" width="19" height="12" rx="5"/>
      <rect x="25" y="122" width="19" height="12" rx="5"/>
      <rect x="25" y="158" width="19" height="12" rx="5"/>
      <rect x="212" y="86" width="19" height="12" rx="5"/>
      <rect x="212" y="122" width="19" height="12" rx="5"/>
      <rect x="212" y="158" width="19" height="12" rx="5"/>
    </g>
    <rect x="44" y="44" width="168" height="168" rx="32" fill="url(#${core})"/>
    <rect x="45" y="45" width="166" height="166" rx="31" fill="none" stroke="#ffffff" stroke-opacity="0.14" stroke-width="2"/>
    <g clip-path="url(#${clip})">
      <line x1="44" y1="120" x2="212" y2="120" stroke="#38e8ff" stroke-opacity="0.12" stroke-width="2"/>
      <line x1="123" y1="44" x2="123" y2="212" stroke="#38e8ff" stroke-opacity="0.10" stroke-width="2"/>
      <path d="M 60 120 L 82 120 C 90 120, 94 107, 99 91 C 105 71, 116 71, 123 116 C 130 161, 141 161, 149 135 C 154 119, 160 120, 170 120 L 196 120" fill="none" stroke="#22d3ee" stroke-opacity="0.28" stroke-width="24" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M 60 120 L 82 120 C 90 120, 94 107, 99 91 C 105 71, 116 71, 123 116 C 130 161, 141 161, 149 135 C 154 119, 160 120, 170 120 L 196 120" fill="none" stroke="url(#${wave})" stroke-width="14" stroke-linecap="round" stroke-linejoin="round"/>
    </g>
    <circle cx="123" cy="116" r="24" fill="url(#${halo})"/>
    <circle cx="123" cy="116" r="10.5" fill="#f59e0b"/>
    <circle cx="123" cy="116" r="4.2" fill="#fef3c7"/>
    <rect x="74" y="177" width="76" height="10" rx="5" fill="#e2e8f0" fill-opacity="0.92"/>
    <circle cx="166" cy="182" r="5" fill="#38e8ff"/>
  </svg>`
}
