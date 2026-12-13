/**
 * Holmgatan: avdelningar i butiken, i den ordning man går genom den.
 * Namnen följer kategorierna i ingredienser.md. Samma lista finns i
 * selfhost-holmgatan/categorizer/sektioner.txt (som kategoriseringstjänsten
 * svarar med). Ändra båda samtidigt.
 */
export const HOLMGATAN_STORE_SECTIONS: string[] = [
  "Frukt & grönt",
  "Bröd",
  "Kött & fågel",
  "Chark",
  "Fisk & skaldjur",
  "Färdigmat",
  "Ost",
  "Mejeri & ägg",
  "Pasta, ris & gryn",
  "Konserver",
  "Fond & buljong",
  "Världens mat",
  "Såser & smaksättare",
  "Olja & vinäger",
  "Kryddor",
  "Bakning",
  "Nötter, frön & torkad frukt",
  "Dryck",
  "Fryst",
  "Hushåll & hygien",
  "Övrigt",
];

/** RecipeSages egna kategorinycklar (äldre poster) översatta till våra avdelningar. */
export const HOLMGATAN_LEGACY_CATEGORY_MAP: Record<string, string> = {
  produce: "Frukt & grönt",
  bakery: "Bröd",
  meat: "Kött & fågel",
  seafood: "Fisk & skaldjur",
  dairy: "Mejeri & ägg",
  grocery: "Pasta, ris & gryn",
  canned: "Konserver",
  condiments: "Såser & smaksättare",
  spices: "Kryddor",
  baking: "Bakning",
  beverages: "Dryck",
  liquor: "Dryck",
  frozen: "Fryst",
  nonfood: "Hushåll & hygien",
};
