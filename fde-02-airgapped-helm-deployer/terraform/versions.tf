terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Real deployments keep state in an encrypted S3 bucket inside the same
  # account, e.g.:
  # backend "s3" { bucket = "acme-tf-state" key = "ai-airgap/terraform.tfstate" region = "us-east-1" use_lockfile = true encrypt = true }
}

provider "aws" {
  region = var.region

  # Tags on every resource: auditors and cost reports both rely on them.
  default_tags {
    tags = {
      Project   = var.name
      ManagedBy = "terraform"
      Network   = "air-gapped"
    }
  }
}
