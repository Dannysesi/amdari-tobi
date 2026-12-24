import { redirect } from "next/navigation";
import { signIn } from "@/auth";
import { getAuthorizedSession } from "@/lib/auth-guard";

export default async function LoginPage() {
  const user = await getAuthorizedSession();
  if (user) {
    redirect("/");
  }

  async function handleGoogleSignIn() {
    "use server";
    await signIn("google", { redirectTo: "/" });
  }

  return (
    <div className="login-shell">
      <div className="card login-card">
        <h1 style={{ marginBottom: 8 }}>Amdari Call System</h1>
        <p className="mut sm" style={{ marginBottom: 20 }}>
          Sign in with an approved Amdari Google account to view calls, follow-ups, and system
          health.
        </p>
        <form action={handleGoogleSignIn}>
          <button className="btn main" type="submit" style={{ width: "100%" }}>
            Sign in with Google
          </button>
        </form>
      </div>
    </div>
  );
}
