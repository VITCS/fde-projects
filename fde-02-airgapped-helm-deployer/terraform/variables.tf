variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "ai-airgap"
}

variable "region" {
  description = "AWS region (works the same in GovCloud, e.g. us-gov-west-1)."
  type        = string
  default     = "us-east-1"
}

variable "vpc_cidr" {
  description = "Private address range for the VPC. Must be RFC 1918 (10/8, 172.16/12, 192.168/16)."
  type        = string
  default     = "10.42.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && can(regex("^(10\\.|172\\.(1[6-9]|2[0-9]|3[01])\\.|192\\.168\\.)", var.vpc_cidr))
    error_message = "vpc_cidr must be a private (RFC 1918) range. Public address space has no place in an air-gapped VPC."
  }
}

variable "az_count" {
  description = "How many availability zones to spread subnets and nodes across."
  type        = number
  default     = 3
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.34"
}

variable "node_instance_type" {
  description = "Worker node size. LLMs on CPU like memory; use a GPU type (g6.xlarge) for bigger models."
  type        = string
  default     = "m7i.2xlarge"
}

variable "node_count" {
  description = "Number of worker nodes."
  type        = number
  default     = 2
}

variable "admin_principal_arns" {
  description = "IAM roles/users (e.g. your SSO admin role) that get cluster-admin on EKS."
  type        = list(string)
  default     = []
}

variable "enable_admin_host" {
  description = "Create a private jump host (SSM only, no SSH, no public IP) to run install.sh from inside the VPC."
  type        = bool
  default     = true
}
