# Copy to ci.tfvars (git-ignored) and fill in.
github_repository = "lrasata/claim-relay"

# If the repository uses GitHub's immutable OIDC subject (owner and repo IDs in the "sub" claim),
# read yours from GET https://api.github.com/repos/<owner>/<name>/actions/oidc/customization/sub
# github_subject_prefix = "repo:<owner>@<owner-id>/claim-relay@<repo-id>"

# Set to false if the account already has the GitHub OIDC provider (another project created it).
create_oidc_provider = false
