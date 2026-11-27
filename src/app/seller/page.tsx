import { SellerStudio } from "@/components/seller/seller-studio";

export default async function SellerPage({ searchParams }: { searchParams: Promise<{ tab?: string }> }) {
  const { tab } = await searchParams;
  const initial = tab === "inventory" || tab === "listings" || tab === "ebay" ? tab : "intake";
  return <SellerStudio initialTab={initial} />;
}
