const timeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const decimalFormatter1 = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

const decimalFormatter3 = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 3,
  maximumFractionDigits: 3,
});

export function formatTimestamp(isoString) {
  if (!isoString) return "Not recorded";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return String(isoString);
  return dateTimeFormatter.format(parsed);
}

export function formatTimeOnly(isoString) {
  if (!isoString) return "--:--:--";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return String(isoString);
  return timeFormatter.format(parsed);
}

export function formatFixed1(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return null;
  }
  return decimalFormatter1.format(Number(val));
}

export function formatFixed3(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return null;
  }
  return decimalFormatter3.format(Number(val));
}
