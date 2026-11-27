# `terraform test` — policy-as-code for the air gap. Runs fully offline against
# a MOCK AWS provider: no account, no credentials, no cost.

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["us-east-1a", "us-east-1b", "us-east-1c"] }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef0" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::ai-airgap-bundles-test" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:us-east-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_eks_cluster" {
    defaults = { arn = "arn:aws:eks:us-east-1:123456789012:cluster/ai-airgap" }
  }
  mock_resource "aws_launch_template" {
    defaults = { id = "lt-0123456789abcdef0", latest_version = 1 }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:123456789012:log-group:mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:us-east-1:123456789012:repository/ai-stack/mock" }
  }
}

variables {
  admin_principal_arns = ["arn:aws:iam::123456789012:role/Admin"]
}

run "no_public_paths" {
  command = apply # against the mock: nothing is created in AWS

  assert {
    condition     = aws_eks_cluster.this.vpc_config[0].endpoint_public_access == false
    error_message = "The EKS API must not have a public endpoint."
  }
  assert {
    condition     = alltrue([for s in aws_subnet.private : s.map_public_ip_on_launch == false])
    error_message = "Subnets must never hand out public IPs."
  }
  assert {
    condition     = length(aws_route_table.private.route) == 0
    error_message = "The private route table must have no routes (no 0.0.0.0/0, no ::/0)."
  }
  assert {
    condition     = aws_vpc.this.assign_generated_ipv6_cidr_block == false
    error_message = "IPv6 must stay off: it is a separate path to the internet."
  }
  assert {
    condition     = length(aws_security_group.endpoints.egress) == 0
    error_message = "Endpoint security group must allow nothing outbound."
  }
  assert {
    condition     = alltrue([for r in aws_security_group.endpoints.ingress : length(r.cidr_blocks) == 1 && r.cidr_blocks[0] == var.vpc_cidr && r.from_port == 443])
    error_message = "Endpoint security group: HTTPS in from the VPC CIDR only."
  }
  assert {
    condition     = length(aws_default_security_group.default.ingress) == 0 && length(aws_default_security_group.default.egress) == 0
    error_message = "The default security group must have no rules."
  }
  assert {
    condition     = alltrue([for e in aws_vpc_endpoint.interface : e.private_dns_enabled])
    error_message = "Interface endpoints need private DNS so AWS names resolve inside the VPC."
  }
  assert {
    condition     = alltrue([for r in aws_ecr_repository.this : r.image_tag_mutability == "IMMUTABLE"])
    error_message = "ECR tags must be immutable."
  }
  assert {
    condition     = aws_instance.admin[0].associate_public_ip_address == false && aws_instance.admin[0].metadata_options[0].http_tokens == "required"
    error_message = "Admin host: no public IP, IMDSv2 only."
  }
  assert {
    condition     = aws_launch_template.node.metadata_options[0].http_tokens == "required" && aws_launch_template.node.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "Nodes: IMDSv2 only, and pods must not reach instance metadata."
  }
}

run "rejects_public_cidr" {
  command = plan

  variables {
    vpc_cidr = "8.8.0.0/16"
  }

  expect_failures = [var.vpc_cidr]
}
