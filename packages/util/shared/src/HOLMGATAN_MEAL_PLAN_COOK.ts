/**
 * Holmgatan: vem som lagar en rätt i måltidsplanen. Sparas som en rad i
 * postens anteckningar ("Lagas av: Namn"), så att databasen och API:et inte
 * behöver ändras.
 */
const COOK_PREFIX = "Lagas av: ";
const COOK_LINE = /^Lagas av: (.+)$/m;

export const getMealPlanCook = (notes: string | null | undefined) =>
  notes?.match(COOK_LINE)?.[1].trim() || null;

export const stripMealPlanCook = (notes: string | null | undefined) =>
  (notes || "").replace(COOK_LINE, "").replace(/^\n+/, "");

export const setMealPlanCook = (
  notes: string | null | undefined,
  name: string | null,
) => {
  const rest = stripMealPlanCook(notes);
  if (!name) return rest;
  return COOK_PREFIX + name + (rest ? "\n" + rest : "");
};
