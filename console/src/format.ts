export function whole(n: number): string {
  return Math.round(n).toLocaleString("en-US");
}

// A change in value, always carrying its sign.
export function signed(n: number, digits = 0): string {
  const rounded = Number(n.toFixed(digits));
  const size = Math.abs(rounded).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${rounded < 0 ? "−" : "+"}${size}`;
}
