/**
 * Holmgatan: avdelningar i butiken, i den ordning man går genom den.
 * Samma lista finns i selfhost-holmgatan/categorizer/sektioner.txt (som
 * kategoriseringstjänsten svarar med). Ändra båda samtidigt.
 */
export const HOLMGATAN_STORE_SECTIONS: string[] = [
  "Frukt & grönt",
  "Bröd & bageri",
  "Kött & fågel",
  "Chark & pålägg",
  "Fisk & skaldjur",
  "Färdigmat & vegetariskt",
  "Ost",
  "Mejeri & ägg",
  "Pasta, ris & gryn",
  "Konserver & buljong",
  "Världens mat",
  "Oljor, vinäger & såser",
  "Kryddor",
  "Bakning",
  "Frukost & sylt",
  "Snacks & godis",
  "Dryck",
  "Fryst",
  "Hushåll & hygien",
];

/** RecipeSages egna kategorinycklar (äldre poster) översatta till våra avdelningar. */
export const HOLMGATAN_LEGACY_CATEGORY_MAP: Record<string, string> = {
  produce: "Frukt & grönt",
  bakery: "Bröd & bageri",
  meat: "Kött & fågel",
  seafood: "Fisk & skaldjur",
  dairy: "Mejeri & ägg",
  grocery: "Pasta, ris & gryn",
  canned: "Konserver & buljong",
  condiments: "Oljor, vinäger & såser",
  spices: "Kryddor",
  baking: "Bakning",
  beverages: "Dryck",
  liquor: "Dryck",
  frozen: "Fryst",
  nonfood: "Hushåll & hygien",
};
