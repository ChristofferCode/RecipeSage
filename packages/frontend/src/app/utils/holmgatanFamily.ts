/**
 * Holmgatan: id för alla andra användare på servern. Nya inköpslistor och
 * måltidsplaner delas med dem från början; man tar bort dem man inte vill dela med.
 */
export async function getHolmgatanFamilyUserIds(): Promise<string[]> {
  try {
    const res = await fetch("/veckans/api/users", {
      headers: { authorization: "Bearer " + localStorage.getItem("token") },
    });
    if (res.ok) return (await res.json()).ids || [];
  } catch (e) {
    console.error(e);
  }
  return [];
}
